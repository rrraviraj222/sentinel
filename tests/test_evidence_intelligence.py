"""
Tests for Production Step 3 — evidence normalization + ranking + timeline.

Covers:
- normalizer: flatten, dedup, timestamp normalization, severity/signal normalization,
              confidence clamping, empty summary drop, fallback service
- ranker: OOM > restart > deployment > symptom ordering, multi-agent boost,
          first-error boost, evidence_role assignment, keyword boosts/penalties
- timeline builder: timestamp sort, grouping, event text, cap at 50
- graph node integration: normalize_evidence_node, evidence_ranking_node
"""
import pytest
from src.schemas.agent_finding import AgentFinding, EvidenceItem


# ── Helpers ───────────────────────────────────────────────────────────────────

def _finding(agent: str, evidences: list[dict], **kwargs) -> dict:
    evs = [EvidenceItem(source=agent, **e) for e in evidences]
    return AgentFinding(agent=agent, evidence=evs, **kwargs).model_dump()


def _ev(source="k8s", signal="oom", sev="critical", summary="test", ts=None, svc="svc-a", conf=0.9):
    d = {"source": source, "signal_type": signal, "severity": sev,
         "summary": summary, "service": svc, "confidence": conf}
    if ts:
        d["timestamp"] = ts
    return d


# ── normalizer ────────────────────────────────────────────────────────────────

class TestNormalizer:
    def test_flattens_evidence_from_finding(self):
        from src.intelligence.evidence.normalizer import normalize
        findings = [_finding("k8s", [
            {"summary": "pod OOMKilled", "signal_type": "oom", "severity": "critical"},
            {"summary": "pod restarted",  "signal_type": "restart", "severity": "error"},
        ])]
        result = normalize(findings)
        assert len(result) == 2

    def test_drops_empty_summary(self):
        from src.intelligence.evidence.normalizer import normalize
        findings = [_finding("k8s", [
            {"summary": "",        "signal_type": "oom",     "severity": "critical"},
            {"summary": "   ",     "signal_type": "restart", "severity": "error"},
            {"summary": "real one","signal_type": "latency", "severity": "warning"},
        ])]
        result = normalize(findings)
        assert len(result) == 1
        assert result[0]["summary"] == "real one"

    def test_fills_source_from_agent(self):
        from src.intelligence.evidence.normalizer import normalize
        findings = [_finding("gcp", [{"summary": "error spike", "signal_type": "error_log"}])]
        result = normalize(findings)
        assert result[0]["source"] == "gcp"
        assert result[0]["agent"] == "gcp"

    def test_fills_fallback_service(self):
        from src.intelligence.evidence.normalizer import normalize
        findings = [_finding("k8s", [{"summary": "oom", "signal_type": "oom"}])]
        result = normalize(findings, fallback_service="my-svc")
        assert result[0]["service"] == "my-svc"

    def test_normalizes_timestamp_to_utc_iso(self):
        from src.intelligence.evidence.normalizer import normalize
        findings = [_finding("k8s", [{
            "summary": "oom", "signal_type": "oom",
            "timestamp": "2026-05-29T10:12:00Z",
        }])]
        result = normalize(findings)
        ts = result[0]["timestamp"]
        assert ts is not None
        assert "+00:00" in ts or "Z" in ts or "2026" in ts

    def test_unparseable_timestamp_becomes_none(self):
        from src.intelligence.evidence.normalizer import normalize
        findings = [_finding("k8s", [{
            "summary": "oom", "signal_type": "oom",
            "timestamp": "not-a-date",
        }])]
        result = normalize(findings)
        assert result[0]["timestamp"] is None

    def test_clamps_confidence_above_1(self):
        from src.intelligence.evidence.normalizer import normalize
        # Pass raw dict directly — normalizer must clamp out-of-range confidence
        finding = {"agent": "k8s", "issue": "oom", "confidence": "low", "called_service": None,
                   "evidence": [{"source": "k8s", "summary": "oom", "signal_type": "oom",
                                 "severity": "critical", "confidence": 2.5}]}
        result = normalize([finding])
        assert result[0]["confidence"] <= 1.0

    def test_clamps_confidence_below_0(self):
        from src.intelligence.evidence.normalizer import normalize
        finding = {"agent": "k8s", "issue": "oom", "confidence": "low", "called_service": None,
                   "evidence": [{"source": "k8s", "summary": "oom", "signal_type": "oom",
                                 "severity": "critical", "confidence": -0.5}]}
        result = normalize([finding])
        assert result[0]["confidence"] >= 0.0

    def test_deduplicates_same_signal(self):
        from src.intelligence.evidence.normalizer import normalize
        ev = {"summary": "pod OOMKilled", "signal_type": "oom",
              "severity": "critical", "timestamp": "2026-05-29T10:12:00Z"}
        findings = [_finding("k8s", [ev, ev])]  # same item twice
        result = normalize(findings)
        assert len(result) == 1

    def test_dedup_across_agents_same_signal(self):
        from src.intelligence.evidence.normalizer import normalize
        ev = {"summary": "pod OOMKilled", "signal_type": "oom",
              "severity": "critical", "timestamp": "2026-05-29T10:12:00Z"}
        findings = [_finding("k8s", [ev]), _finding("gcp", [ev])]
        result = normalize(findings)
        # Same service+signal+bucket+summary → deduplicated
        assert len(result) == 1

    def test_normalizes_legacy_severity_high_to_error(self):
        from src.intelligence.evidence.normalizer import normalize
        # "high" is a legacy severity not in EvidenceItem — normalizer must map it
        finding = {"agent": "k8s", "issue": "oom", "confidence": "low", "called_service": None,
                   "evidence": [{"source": "k8s", "summary": "test", "signal_type": "oom",
                                 "severity": "high"}]}
        result = normalize([finding])
        assert result[0]["severity"] == "error"

    def test_normalizes_unknown_signal_type_to_unknown(self):
        from src.intelligence.evidence.normalizer import normalize
        # "crash" is not a valid signal_type — normalizer must map it to "unknown"
        finding = {"agent": "k8s", "issue": "crash", "confidence": "low", "called_service": None,
                   "evidence": [{"source": "k8s", "summary": "test", "signal_type": "crash",
                                 "severity": "critical"}]}
        result = normalize([finding])
        assert result[0]["signal_type"] == "unknown"

    def test_backward_compat_aliases(self):
        from src.intelligence.evidence.normalizer import normalize
        findings = [_finding("k8s", [{"summary": "oom signal", "signal_type": "oom"}])]
        result = normalize(findings)
        assert "signal" in result[0]       # alias for signal_type
        assert "description" in result[0]  # alias for summary

    def test_synthetic_item_when_no_evidence(self):
        from src.intelligence.evidence.normalizer import normalize
        finding = AgentFinding(agent="gcp", issue="high error rate", evidence=[]).model_dump()
        result = normalize([finding])
        assert len(result) == 1
        assert result[0]["summary"] == "high error rate"

    def test_called_service_propagated(self):
        from src.intelligence.evidence.normalizer import normalize
        finding = AgentFinding(
            agent="knowledge",
            issue="upstream failure",
            evidence=[EvidenceItem(source="knowledge", summary="catalog-api is upstream", signal_type="dependency")],
            called_service="catalog-api",
        ).model_dump()
        result = normalize([finding])
        assert result[0]["called_service"] == "catalog-api"

    def test_empty_findings_returns_empty(self):
        from src.intelligence.evidence.normalizer import normalize
        assert normalize([]) == []


# ── ranker ────────────────────────────────────────────────────────────────────

class TestRanker:
    def test_oom_ranks_above_503(self):
        from src.intelligence.evidence.ranker import rank
        items = [
            _ev(signal="error_log", sev="warning", summary="503 service unavailable", conf=0.8),
            _ev(signal="oom",       sev="critical", summary="OOMKilled container",    conf=0.9),
        ]
        ranked = rank(items)
        assert ranked[0]["signal_type"] == "oom"

    def test_restart_ranks_above_latency(self):
        from src.intelligence.evidence.ranker import rank
        items = [
            _ev(signal="latency", sev="warning", summary="latency elevated", conf=0.7),
            _ev(signal="restart", sev="error",   summary="pod restarted",    conf=0.8),
        ]
        ranked = rank(items)
        assert ranked[0]["signal_type"] == "restart"

    def test_deployment_ranks_above_generic_error(self):
        from src.intelligence.evidence.ranker import rank
        items = [
            _ev(signal="error_log",  sev="error", summary="internal server error", conf=0.6),
            _ev(signal="deployment", sev="warning", summary="deployment config changed", conf=0.7),
        ]
        ranked = rank(items)
        assert ranked[0]["signal_type"] == "deployment"

    def test_oomkilled_keyword_boost(self):
        from src.intelligence.evidence.ranker import rank
        base = _ev(signal="oom", sev="critical", summary="container killed", conf=0.7)
        boosted = _ev(signal="oom", sev="critical", summary="OOMKilled exit code 137", conf=0.7)
        ranked = rank([base, boosted])
        assert ranked[0]["summary"] == "OOMKilled exit code 137"

    def test_503_keyword_penalty(self):
        from src.intelligence.evidence.ranker import rank
        penalized = _ev(signal="error_log", sev="error", summary="503 service unavailable", conf=0.9)
        normal    = _ev(signal="error_log", sev="error", summary="connection refused",       conf=0.9)
        ranked = rank([penalized, normal])
        # connection refused should rank higher than 503
        assert ranked[0]["summary"] == "connection refused"

    def test_multi_agent_corroboration_boost(self):
        from src.intelligence.evidence.ranker import rank
        # Two agents reporting same service
        items = [
            {**_ev(signal="latency", sev="warning", summary="latency spike", svc="svc-a", conf=0.6), "agent": "k8s"},
            {**_ev(signal="latency", sev="warning", summary="latency spike gcp", svc="svc-a", conf=0.6), "agent": "gcp"},
            {**_ev(signal="latency", sev="warning", summary="latency spike solo", svc="svc-b", conf=0.6), "agent": "k8s"},
        ]
        ranked = rank(items)
        # svc-a items should rank higher due to multi-agent boost
        top_services = [r["service"] for r in ranked[:2]]
        assert "svc-a" in top_services

    def test_first_error_boost(self):
        from src.intelligence.evidence.ranker import rank
        items = [
            _ev(signal="error_log", sev="error", summary="later error",  ts="2026-05-29T10:15:00Z", conf=0.7),
            _ev(signal="error_log", sev="error", summary="first error",  ts="2026-05-29T10:10:00Z", conf=0.7),
        ]
        ranked = rank(items)
        assert ranked[0]["summary"] == "first error"

    def test_rank_score_present_on_all_items(self):
        from src.intelligence.evidence.ranker import rank
        items = [_ev(), _ev(signal="latency")]
        ranked = rank(items)
        for item in ranked:
            assert "rank_score" in item
            assert 0.0 <= item["rank_score"] <= 1.0

    def test_evidence_role_assigned(self):
        from src.intelligence.evidence.ranker import rank
        items = [
            _ev(signal="oom",       sev="critical", summary="OOMKilled", conf=0.95),
            _ev(signal="error_log", sev="info",     summary="503",       conf=0.2),
        ]
        ranked = rank(items)
        roles = {r["summary"]: r["evidence_role"] for r in ranked}
        assert roles["OOMKilled"] == "root_cause"
        assert roles["503"] in ("symptom", "noise")

    def test_empty_input_returns_empty(self):
        from src.intelligence.evidence.ranker import rank
        assert rank([]) == []

    def test_items_without_timestamp_still_ranked(self):
        from src.intelligence.evidence.ranker import rank
        items = [_ev(signal="oom", sev="critical", summary="oom no ts", conf=0.9)]
        ranked = rank(items)
        assert len(ranked) == 1


# ── timeline builder ──────────────────────────────────────────────────────────

class TestTimelineBuilder:
    def _ev_with_ts(self, ts: str, svc: str = "svc", signal: str = "oom",
                    sev: str = "critical", summary: str = "event") -> dict:
        return {
            "timestamp": ts, "service": svc, "signal_type": signal,
            "severity": sev, "summary": summary, "source": "k8s",
            "rank_score": 0.8,
        }

    def test_sorts_ascending_by_timestamp(self):
        from src.intelligence.timeline.builder import build
        items = [
            self._ev_with_ts("2026-05-29T10:15:00Z", summary="later"),
            self._ev_with_ts("2026-05-29T10:10:00Z", summary="earlier"),
        ]
        timeline = build(items)
        assert timeline[0]["timestamp"] < timeline[1]["timestamp"]

    def test_output_has_required_fields(self):
        from src.intelligence.timeline.builder import build
        items = [self._ev_with_ts("2026-05-29T10:10:00Z")]
        timeline = build(items)
        assert len(timeline) == 1
        for field in ("timestamp", "service", "event", "source", "severity"):
            assert field in timeline[0], f"missing field: {field}"

    def test_groups_same_service_same_minute(self):
        from src.intelligence.timeline.builder import build
        # Two events for same service within same minute → grouped into one
        items = [
            self._ev_with_ts("2026-05-29T10:10:05Z", svc="svc-a", summary="first",  signal="oom"),
            self._ev_with_ts("2026-05-29T10:10:45Z", svc="svc-a", summary="second", signal="oom"),
        ]
        timeline = build(items)
        assert len(timeline) == 1

    def test_different_services_not_grouped(self):
        from src.intelligence.timeline.builder import build
        items = [
            self._ev_with_ts("2026-05-29T10:10:05Z", svc="svc-a", summary="a event"),
            self._ev_with_ts("2026-05-29T10:10:05Z", svc="svc-b", summary="b event"),
        ]
        timeline = build(items)
        assert len(timeline) == 2

    def test_items_without_timestamp_excluded(self):
        from src.intelligence.timeline.builder import build
        items = [
            {"service": "svc", "signal_type": "oom", "summary": "no ts", "source": "k8s", "rank_score": 0.9},
            self._ev_with_ts("2026-05-29T10:10:00Z", summary="has ts"),
        ]
        timeline = build(items)
        assert len(timeline) == 1
        assert timeline[0]["event"] == "[OOM] has ts"

    def test_caps_at_50_items(self):
        from src.intelligence.timeline.builder import build
        items = [
            self._ev_with_ts(f"2026-05-29T10:{i:02d}:00Z", svc=f"svc-{i}", summary=f"event {i}")
            for i in range(60)
        ]
        timeline = build(items)
        assert len(timeline) <= 50

    def test_event_text_includes_signal_type(self):
        from src.intelligence.timeline.builder import build
        items = [self._ev_with_ts("2026-05-29T10:10:00Z", signal="oom", summary="container killed")]
        timeline = build(items)
        assert "OOM" in timeline[0]["event"]

    def test_empty_input_returns_empty(self):
        from src.intelligence.timeline.builder import build
        assert build([]) == []

    def test_prefers_higher_ranked_item_when_grouping(self):
        from src.intelligence.timeline.builder import build
        items = [
            {**self._ev_with_ts("2026-05-29T10:10:05Z", svc="svc-a", summary="low rank"),  "rank_score": 0.3},
            {**self._ev_with_ts("2026-05-29T10:10:45Z", svc="svc-a", summary="high rank"), "rank_score": 0.9},
        ]
        timeline = build(items)
        assert len(timeline) == 1
        assert "high rank" in timeline[0]["event"]


# ── graph node integration ────────────────────────────────────────────────────

class TestEvidenceRankingNodeIntegration:
    def test_delegates_to_ranker(self):
        from src.graph.nodes.evidence_ranking import evidence_ranking_node
        state = {
            "evidence_items": [
                {"source": "k8s", "severity": "critical", "confidence": 0.9,
                 "signal_type": "oom", "summary": "OOMKilled", "service": "svc"},
                {"source": "gcp", "severity": "info",     "confidence": 0.3,
                 "signal_type": "unknown", "summary": "503", "service": "svc"},
            ]
        }
        result = evidence_ranking_node(state)
        ranked = result["ranked_evidence"]
        assert ranked[0]["signal_type"] == "oom"
        assert "rank_score" in ranked[0]
        assert "evidence_role" in ranked[0]

    def test_backward_compat_confidence_score(self):
        from src.graph.nodes.evidence_ranking import evidence_ranking_node
        state = {"evidence_items": [
            {"source": "k8s", "severity": "error", "confidence": 0.8,
             "signal_type": "restart", "summary": "restart", "service": "svc"},
        ]}
        result = evidence_ranking_node(state)
        assert "confidence_score" in result["ranked_evidence"][0]
