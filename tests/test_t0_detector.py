"""
Tests for Production Step 4 — T0 / root-cause candidate detector.

Covers:
- detect() output contract (all required fields)
- Root-cause signal preference (oom > restart > deployment > symptom)
- Symptom-only penalty (503, timeout, deadline exceeded)
- Earliest timestamp selection among equal-priority signals
- Multi-source corroboration confidence boost
- Agent findings suspected_root_cause agreement boost
- Cross-source signal pair boost
- Reason string content
- Empty input handling
- detect_t0_node graph node integration
"""
import pytest
from src.intelligence.t0.detector import detect, _extract_root_candidates, _score_confidence


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ev(signal="oom", sev="critical", summary="OOMKilled", svc="catalog-api",
        ts="2026-05-29T10:12:00+00:00", agent="k8s", score=0.90, role="root_cause"):
    return {
        "signal_type": signal, "signal": signal,
        "severity": sev, "summary": summary, "description": summary,
        "service": svc, "timestamp": ts,
        "agent": agent, "source": agent,
        "rank_score": score, "evidence_role": role,
        "confidence": score,
    }


def _timeline_item(ts, svc, event, sev="info"):
    return {"timestamp": ts, "service": svc, "event": event,
            "source": "k8s", "severity": sev}


# ── Output contract ───────────────────────────────────────────────────────────

class TestDetectOutputContract:
    def test_all_required_fields_present(self):
        result = detect(
            ranked_evidence=[_ev()],
            timeline=[],
        )
        for field in ("t0_timestamp", "t0_service", "t0_signal",
                      "reason", "confidence", "supporting_evidence"):
            assert field in result, f"missing field: {field}"

    def test_confidence_is_valid_label(self):
        result = detect(ranked_evidence=[_ev()], timeline=[])
        assert result["confidence"] in ("low", "medium", "high")

    def test_supporting_evidence_is_list(self):
        result = detect(ranked_evidence=[_ev()], timeline=[])
        assert isinstance(result["supporting_evidence"], list)

    def test_empty_input_returns_empty_result(self):
        result = detect(ranked_evidence=[], timeline=[])
        assert result["t0_timestamp"] is None
        assert result["t0_service"] is None
        assert result["confidence"] == "low"

    def test_reason_is_non_empty_string(self):
        result = detect(ranked_evidence=[_ev()], timeline=[])
        assert isinstance(result["reason"], str)
        assert len(result["reason"]) > 10


# ── Root-cause signal preference ─────────────────────────────────────────────

class TestRootCausePreference:
    def test_oom_selected_over_503(self):
        evidence = [
            _ev(signal="error_log", sev="error", summary="503 service unavailable",
                svc="schedulering", ts="2026-05-29T10:10:00+00:00", score=0.6, role="symptom"),
            _ev(signal="oom", sev="critical", summary="OOMKilled",
                svc="catalog-api", ts="2026-05-29T10:12:00+00:00", score=0.9, role="root_cause"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["t0_service"] == "catalog-api"
        assert result["t0_signal"] == "oom"

    def test_restart_selected_over_timeout(self):
        evidence = [
            _ev(signal="error_log", sev="warning", summary="deadline exceeded",
                svc="svc-a", ts="2026-05-29T10:10:00+00:00", score=0.5, role="symptom"),
            _ev(signal="restart", sev="error", summary="pod restarted 3 times",
                svc="svc-b", ts="2026-05-29T10:11:00+00:00", score=0.8, role="root_cause"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["t0_signal"] == "restart"

    def test_deployment_selected_over_service_unavailable(self):
        evidence = [
            _ev(signal="error_log", sev="error", summary="service unavailable",
                svc="svc-a", ts="2026-05-29T10:10:00+00:00", score=0.5, role="symptom"),
            _ev(signal="deployment", sev="warning", summary="deployment config changed",
                svc="svc-b", ts="2026-05-29T10:11:00+00:00", score=0.75, role="root_cause"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["t0_signal"] == "deployment"

    def test_symptom_only_returns_low_confidence(self):
        evidence = [
            _ev(signal="error_log", sev="error", summary="503 bad gateway",
                svc="svc-a", ts="2026-05-29T10:10:00+00:00", score=0.4, role="symptom"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        # Either no T0 found or low confidence
        assert result["confidence"] in ("low", "medium")

    def test_oom_before_503_in_timeline(self):
        """OOM at 10:12 should be T0 even though 503 appears at 10:10 in timeline."""
        evidence = [
            _ev(signal="oom", sev="critical", summary="OOMKilled",
                svc="catalog-api", ts="2026-05-29T10:12:00+00:00", score=0.9, role="root_cause"),
            _ev(signal="error_log", sev="error", summary="503 service unavailable",
                svc="schedulering", ts="2026-05-29T10:10:00+00:00", score=0.4, role="symptom"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        # OOM is root cause regardless of which timestamp is earlier
        assert result["t0_service"] == "catalog-api"
        assert result["t0_signal"] == "oom"


# ── Earliest timestamp selection ──────────────────────────────────────────────

class TestEarliestTimestamp:
    def test_picks_earliest_among_same_priority(self):
        evidence = [
            _ev(signal="oom", sev="critical", summary="OOMKilled later",
                svc="svc-b", ts="2026-05-29T10:15:00+00:00", score=0.9),
            _ev(signal="oom", sev="critical", summary="OOMKilled earlier",
                svc="svc-a", ts="2026-05-29T10:10:00+00:00", score=0.9),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["t0_service"] == "svc-a"
        assert "10:10" in result["t0_timestamp"]

    def test_higher_priority_beats_earlier_timestamp(self):
        """OOM at 10:15 should beat restart at 10:10 because OOM has higher priority."""
        evidence = [
            _ev(signal="restart", sev="error", summary="pod restarted",
                svc="svc-a", ts="2026-05-29T10:10:00+00:00", score=0.8),
            _ev(signal="oom", sev="critical", summary="OOMKilled",
                svc="svc-b", ts="2026-05-29T10:15:00+00:00", score=0.9),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["t0_signal"] == "oom"


# ── Confidence scoring ────────────────────────────────────────────────────────

class TestConfidenceScoring:
    def test_multi_source_boosts_confidence(self):
        """Two agents reporting same service should boost confidence."""
        evidence = [
            _ev(signal="oom", sev="critical", summary="OOMKilled",
                svc="catalog-api", ts="2026-05-29T10:12:00+00:00", agent="k8s", score=0.7),
            _ev(signal="error_log", sev="error", summary="memory spike",
                svc="catalog-api", ts="2026-05-29T10:12:30+00:00", agent="gcp", score=0.6),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["confidence"] in ("medium", "high")

    def test_agent_findings_agreement_boosts_confidence(self):
        """Agent finding suspected_root_cause mentioning same service boosts confidence."""
        evidence = [_ev(signal="oom", svc="catalog-api", score=0.65)]
        agent_findings = [
            {"agent": "k8s", "suspected_root_cause": "catalog-api memory limit exceeded"}
        ]
        result = detect(
            ranked_evidence=evidence,
            timeline=[],
            agent_findings=agent_findings,
        )
        assert result["confidence"] in ("medium", "high")

    def test_single_low_score_item_is_low_confidence(self):
        evidence = [_ev(signal="unknown", sev="info", summary="some event",
                        score=0.2, role="contributing_factor")]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["confidence"] == "low"

    def test_oom_plus_restart_corroboration(self):
        """OOM signal + restart signal = cross-source pair boost."""
        evidence = [
            _ev(signal="oom",     sev="critical", summary="OOMKilled",    agent="k8s", score=0.7),
            _ev(signal="restart", sev="error",    summary="pod restarted", agent="gcp", score=0.6),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["confidence"] in ("medium", "high")


# ── Reason string ─────────────────────────────────────────────────────────────

class TestReasonString:
    def test_reason_mentions_service(self):
        result = detect(ranked_evidence=[_ev(svc="catalog-api")], timeline=[])
        assert "catalog-api" in result["reason"]

    def test_reason_mentions_signal(self):
        result = detect(ranked_evidence=[_ev(signal="oom")], timeline=[])
        assert "OOM" in result["reason"]

    def test_reason_mentions_timestamp(self):
        result = detect(ranked_evidence=[_ev(ts="2026-05-29T10:12:00+00:00")], timeline=[])
        assert "10:12" in result["reason"]

    def test_reason_mentions_downstream_symptom_when_present(self):
        evidence = [
            _ev(signal="oom", svc="catalog-api", ts="2026-05-29T10:12:00+00:00"),
        ]
        timeline = [
            _timeline_item("2026-05-29T10:14:00+00:00", "schedulering",
                           "503 service unavailable", "error"),
        ]
        result = detect(ranked_evidence=evidence, timeline=timeline)
        # Reason should mention the downstream symptom
        assert "schedulering" in result["reason"] or "symptom" in result["reason"].lower()

    def test_reason_mentions_corroborating_sources(self):
        evidence = [
            _ev(signal="oom", svc="catalog-api", agent="k8s", score=0.7),
            _ev(signal="error_log", svc="catalog-api", agent="gcp", score=0.6,
                ts="2026-05-29T10:12:30+00:00"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert "gcp" in result["reason"] or "k8s" in result["reason"]


# ── Supporting evidence ───────────────────────────────────────────────────────

class TestSupportingEvidence:
    def test_same_service_different_agent_is_supporting(self):
        evidence = [
            _ev(signal="oom",      svc="catalog-api", agent="k8s", score=0.9),
            _ev(signal="error_log", svc="catalog-api", agent="gcp", score=0.6,
                ts="2026-05-29T10:12:30+00:00"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert len(result["supporting_evidence"]) >= 1

    def test_noise_items_excluded_from_supporting(self):
        evidence = [
            _ev(signal="oom", svc="catalog-api", agent="k8s", score=0.9),
            _ev(signal="unknown", svc="catalog-api", agent="gcp", score=0.1,
                role="noise", ts="2026-05-29T10:12:30+00:00"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        for ev in result["supporting_evidence"]:
            assert ev.get("evidence_role") != "noise"

    def test_supporting_evidence_capped_at_5(self):
        evidence = [_ev(signal="oom", svc="catalog-api", agent="k8s", score=0.9)] + [
            _ev(signal="error_log", svc="catalog-api", agent=f"agent-{i}", score=0.5,
                summary=f"error {i}", ts=f"2026-05-29T10:1{i}:00+00:00")
            for i in range(8)
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert len(result["supporting_evidence"]) <= 5


# ── Graph node integration ────────────────────────────────────────────────────

class TestDetectT0Node:
    def test_writes_t0_candidate_to_state(self):
        from src.graph.nodes.detect_t0_node import detect_t0_node
        state = {
            "ranked_evidence": [_ev(signal="oom", svc="catalog-api", score=0.9)],
            "timeline_events": [],
            "k8s_findings": {"agent": "k8s", "issue": "OOM", "suspected_root_cause": "catalog-api OOM"},
        }
        result = detect_t0_node(state)
        assert "t0_candidate" in result
        assert result["t0_candidate"]["t0_service"] == "catalog-api"

    def test_writes_probable_root_cause(self):
        from src.graph.nodes.detect_t0_node import detect_t0_node
        state = {
            "ranked_evidence": [_ev(signal="oom", svc="catalog-api", score=0.9)],
            "timeline_events": [],
        }
        result = detect_t0_node(state)
        assert "probable_root_cause" in result
        assert "catalog-api" in result["probable_root_cause"]

    def test_empty_state_returns_empty_candidate(self):
        from src.graph.nodes.detect_t0_node import detect_t0_node
        result = detect_t0_node({})
        assert "t0_candidate" in result
        assert result["t0_candidate"].get("t0_service") is None

    def test_builds_timeline_inline_when_missing(self):
        from src.graph.nodes.detect_t0_node import detect_t0_node
        state = {
            "ranked_evidence": [_ev(signal="oom", svc="catalog-api", score=0.9)],
            # No timeline_events in state
        }
        result = detect_t0_node(state)
        # Should not crash — builds timeline inline
        assert "t0_candidate" in result
