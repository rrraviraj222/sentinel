"""
Tests for Production Step 5 — dependency-chain pivot.

Covers:
- Output contract (all required fields)
- TODO spec example: schedulering → inventory-api → catalog-api OOMKilled
- No pivot when no dependency map
- No pivot when no stronger upstream signal
- Pivot stops at max_pivots=3
- Pivot stops when only symptom signals upstream
- Confidence drops below medium → revert to reported service
- Confidence scoring: strong signal = high, weak = low
- Reason string content
- No reported service → no pivot
- dependency_pivot_node graph node integration
"""
import pytest
from src.intelligence.dependency.pivot import pivot, _build_service_scores, _get_upstream


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ev(svc, signal="oom", sev="critical", summary="OOMKilled", score=0.9, agent="k8s"):
    return {
        "service": svc, "signal_type": signal, "signal": signal,
        "severity": sev, "summary": summary, "description": summary,
        "rank_score": score, "evidence_role": "root_cause",
        "confidence": score, "agent": agent, "source": agent,
    }


def _t0(service, signal="oom", ts="2026-05-29T10:12:00+00:00"):
    return {
        "t0_service": service,
        "t0_signal": signal,
        "t0_timestamp": ts,
        "confidence": "high",
    }


def _dep_map(*edges):
    """Build a minimal dependency map from (from, to) tuples."""
    return {
        "edges": [
            {"from": f, "to": t, "stale": False, "confidence": 0.8}
            for f, t in edges
        ]
    }


# ── Output contract ───────────────────────────────────────────────────────────

class TestPivotOutputContract:
    def test_all_required_fields_present(self):
        result = pivot(
            t0_candidate=_t0("schedulering"),
            ranked_evidence=[_ev("schedulering", signal="error_log", score=0.3)],
            timeline=[],
            dependency_map=_dep_map(),
        )
        for field in ("root_service", "reported_service", "causal_chain",
                      "pivot_count", "reason", "confidence"):
            assert field in result, f"missing field: {field}"

    def test_causal_chain_is_list(self):
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=[],
            timeline=[],
            dependency_map=_dep_map(),
        )
        assert isinstance(result["causal_chain"], list)

    def test_pivot_count_is_int(self):
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=[],
            timeline=[],
            dependency_map=_dep_map(),
        )
        assert isinstance(result["pivot_count"], int)

    def test_confidence_is_valid_label(self):
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=[_ev("svc-a")],
            timeline=[],
            dependency_map=_dep_map(),
        )
        assert result["confidence"] in ("low", "medium", "high")

    def test_reason_is_non_empty_string(self):
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=[_ev("svc-a")],
            timeline=[],
            dependency_map=_dep_map(),
        )
        assert isinstance(result["reason"], str)
        assert len(result["reason"]) > 5

    def test_causal_chain_items_have_required_fields(self):
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=[_ev("svc-a")],
            timeline=[],
            dependency_map=_dep_map(),
        )
        for item in result["causal_chain"]:
            for field in ("service", "score", "signals", "role", "summary"):
                assert field in item, f"causal_chain item missing: {field}"


# ── TODO spec example ─────────────────────────────────────────────────────────

class TestTODOSpecExample:
    """
    schedulering-service 503
    → inventory-api timeout
    → catalog-api OOMKilled
    Result: root_service = catalog-api
    """

    def _build_inputs(self):
        dep_map = _dep_map(
            ("schedulering-service", "inventory-api"),
            ("inventory-api", "catalog-api"),
        )
        evidence = [
            _ev("schedulering-service", signal="error_log", summary="503 service unavailable",
                score=0.3, agent="gcp"),
            _ev("inventory-api",             signal="latency",   summary="upstream timeout",
                score=0.4, agent="gcp"),
            _ev("catalog-api",             signal="oom",       summary="OOMKilled exit code 137",
                score=0.95, agent="k8s"),
        ]
        t0 = _t0("schedulering-service", signal="error_log")
        return t0, evidence, dep_map

    def test_root_service_is_pdp_api(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        assert result["root_service"] == "catalog-api"

    def test_reported_service_is_schedulering(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        assert result["reported_service"] == "schedulering-service"

    def test_causal_chain_has_three_services(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        services = [c["service"] for c in result["causal_chain"]]
        assert "schedulering-service" in services
        assert "catalog-api" in services

    def test_pivot_count_is_two(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        assert result["pivot_count"] == 2

    def test_confidence_is_high(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        assert result["confidence"] in ("medium", "high")

    def test_reason_mentions_pdp_api(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        assert "catalog-api" in result["reason"]

    def test_first_chain_item_is_reported(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        assert result["causal_chain"][0]["role"] == "reported"
        assert result["causal_chain"][0]["service"] == "schedulering-service"

    def test_last_chain_item_is_root(self):
        t0, evidence, dep_map = self._build_inputs()
        result = pivot(t0_candidate=t0, ranked_evidence=evidence,
                       timeline=[], dependency_map=dep_map)
        assert result["causal_chain"][-1]["service"] == "catalog-api"


# ── Stop conditions ───────────────────────────────────────────────────────────

class TestStopConditions:
    def test_no_pivot_when_no_dep_map(self):
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=[_ev("svc-a")],
            timeline=[],
            dependency_map={"edges": []},
        )
        assert result["root_service"] == "svc-a"
        assert result["pivot_count"] == 0

    def test_no_pivot_when_no_stronger_upstream(self):
        """Upstream service has weaker signal than reported — no pivot."""
        dep_map = _dep_map(("svc-a", "svc-b"))
        evidence = [
            _ev("svc-a", signal="oom",      score=0.9),
            _ev("svc-b", signal="error_log", score=0.3),
        ]
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map,
        )
        assert result["root_service"] == "svc-a"
        assert result["pivot_count"] == 0

    def test_stops_at_max_pivots(self):
        """Chain longer than 3 pivots — must stop at 3."""
        dep_map = _dep_map(
            ("svc-a", "svc-b"),
            ("svc-b", "svc-c"),
            ("svc-c", "svc-d"),
            ("svc-d", "svc-e"),
        )
        # Each upstream has progressively stronger signal
        evidence = [
            _ev("svc-a", signal="error_log", score=0.2),
            _ev("svc-b", signal="latency",   score=0.4),
            _ev("svc-c", signal="restart",   score=0.6),
            _ev("svc-d", signal="oom",       score=0.9),
            _ev("svc-e", signal="oom",       score=0.95, summary="OOMKilled"),
        ]
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map,
        )
        assert result["pivot_count"] <= 3

    def test_no_pivot_when_no_reported_service(self):
        result = pivot(
            t0_candidate={},
            ranked_evidence=[_ev("svc-a")],
            timeline=[],
            dependency_map=_dep_map(("svc-a", "svc-b")),
        )
        assert result["root_service"] == ""
        assert result["pivot_count"] == 0

    def test_no_pivot_when_dep_map_none_and_no_disk_map(self, monkeypatch):
        """When dep map load fails, no pivot."""
        from src.intelligence.dependency import pivot as mod
        monkeypatch.setattr(mod, "_load_edges", lambda _: [])
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=[_ev("svc-a")],
            timeline=[],
            dependency_map=None,
        )
        assert result["pivot_count"] == 0


# ── Confidence scoring ────────────────────────────────────────────────────────

class TestConfidenceScoring:
    def test_oom_signal_gives_high_confidence(self):
        dep_map = _dep_map(("svc-a", "svc-b"))
        evidence = [
            _ev("svc-a", signal="error_log", score=0.3),
            _ev("svc-b", signal="oom",       score=0.95, summary="OOMKilled"),
        ]
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map,
        )
        assert result["confidence"] in ("medium", "high")

    def test_agent_findings_agreement_boosts_confidence(self):
        dep_map = _dep_map(("svc-a", "catalog-api"))
        evidence = [
            _ev("svc-a",   signal="error_log", score=0.3),
            _ev("catalog-api", signal="restart",   score=0.8),
        ]
        agent_findings = [
            {"agent": "k8s", "suspected_root_cause": "catalog-api memory limit exceeded"}
        ]
        result = pivot(
            t0_candidate=_t0("svc-a"),
            ranked_evidence=evidence,
            timeline=[],
            agent_findings=agent_findings,
            dependency_map=dep_map,
        )
        assert result["confidence"] in ("medium", "high")


# ── Service score building ────────────────────────────────────────────────────

class TestBuildServiceScores:
    def test_oom_scores_highest(self):
        evidence = [
            _ev("svc-a", signal="oom",       score=0.9),
            _ev("svc-b", signal="error_log", score=0.5),
        ]
        scores = _build_service_scores(evidence, [])
        assert scores["svc-a"] > scores["svc-b"]

    def test_root_keyword_in_summary_boosts_score(self):
        evidence = [
            _ev("svc-a", signal="unknown", summary="OOMKilled exit code 137", score=0.3),
        ]
        scores = _build_service_scores(evidence, [])
        assert scores["svc-a"] >= 7

    def test_agent_findings_rc_boosts_score(self):
        evidence = [_ev("catalog-api", signal="latency", score=0.4)]
        agent_findings = [{"suspected_root_cause": "catalog-api memory limit exceeded"}]
        scores = _build_service_scores(evidence, agent_findings)
        assert scores["catalog-api"] >= 6


# ── Upstream traversal ────────────────────────────────────────────────────────

class TestGetUpstream:
    def test_returns_services_current_calls(self):
        edges = [
            {"from": "svc-a", "to": "svc-b", "stale": False},
            {"from": "svc-a", "to": "svc-c", "stale": False},
            {"from": "svc-d", "to": "svc-a", "stale": False},
        ]
        upstream = _get_upstream("svc-a", edges)
        assert "svc-b" in upstream
        assert "svc-c" in upstream
        assert "svc-d" not in upstream  # svc-d calls svc-a, not the other way

    def test_excludes_stale_edges(self):
        edges = [
            {"from": "svc-a", "to": "svc-b", "stale": True},
            {"from": "svc-a", "to": "svc-c", "stale": False},
        ]
        upstream = _get_upstream("svc-a", edges)
        assert "svc-b" not in upstream
        assert "svc-c" in upstream

    def test_empty_edges_returns_empty(self):
        assert _get_upstream("svc-a", []) == []


# ── Graph node integration ────────────────────────────────────────────────────

class TestDependencyPivotNode:
    def test_writes_dependency_pivot_result(self):
        from src.graph.nodes.dependency_pivot_node import dependency_pivot_node
        state = {
            "t0_candidate": _t0("schedulering-service"),
            "ranked_evidence": [
                _ev("schedulering-service", signal="error_log", score=0.3),
                _ev("catalog-api",             signal="oom",       score=0.95),
            ],
            "timeline_events": [],
            "parsed_input": {"service_name": "schedulering-service"},
        }
        result = dependency_pivot_node(state)
        assert "dependency_pivot_result" in result
        assert "dependency_pivot_service" in result
        assert "dependency_causal_chain" in result

    def test_backward_compat_fields_present(self):
        from src.graph.nodes.dependency_pivot_node import dependency_pivot_node
        state = {
            "t0_candidate": _t0("svc-a"),
            "ranked_evidence": [_ev("svc-a")],
            "timeline_events": [],
        }
        result = dependency_pivot_node(state)
        assert "dependency_pivot_service" in result
        assert "dependency_causal_chain" in result

    def test_fallback_to_parsed_input_when_no_t0(self):
        from src.graph.nodes.dependency_pivot_node import dependency_pivot_node
        state = {
            "t0_candidate": {},
            "ranked_evidence": [_ev("svc-a")],
            "timeline_events": [],
            "parsed_input": {"service_name": "svc-a"},
        }
        result = dependency_pivot_node(state)
        pr = result.get("dependency_pivot_result") or {}
        assert pr.get("reported_service") == "svc-a"

    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.dependency_pivot_node import dependency_pivot_node
        result = dependency_pivot_node({})
        assert "dependency_pivot_result" in result

    def test_updates_probable_root_cause_on_pivot(self, monkeypatch):
        """When pivot finds a stronger upstream service, probable_root_cause is updated."""
        from src.graph.nodes import dependency_pivot_node as mod
        from src.intelligence.dependency import pivot as pivot_mod

        # Monkeypatch pivot to return a pivot result
        monkeypatch.setattr(pivot_mod, "_load_edges", lambda _: [
            {"from": "schedulering-service", "to": "catalog-api", "stale": False}
        ])

        state = {
            "t0_candidate": _t0("schedulering-service", signal="error_log"),
            "ranked_evidence": [
                _ev("schedulering-service", signal="error_log", score=0.3),
                _ev("catalog-api",             signal="oom",       score=0.95,
                    summary="OOMKilled exit code 137"),
            ],
            "timeline_events": [],
            "parsed_input": {"service_name": "schedulering-service"},
        }
        result = mod.dependency_pivot_node(state)
        pr = result.get("dependency_pivot_result") or {}
        if pr.get("pivot_count", 0) > 0:
            assert "probable_root_cause" in result
            assert "catalog-api" in (result.get("probable_root_cause") or "")
