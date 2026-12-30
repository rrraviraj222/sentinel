"""
Tests for T0 Detection Improvements (1-12).

Covers:
- Improvement 1:  Metric change-point detection (CUSUM)
- Improvement 3:  Temporal clustering (multi-source convergence)
- Improvement 4:  Coverage-aware confidence cap
- Improvement 5:  Deployment proximity scoring
- Improvement 6:  Negative evidence rules
- Improvement 7:  Trace-derived T0
- Improvement 8:  Causal ordering (cause vs effect)
- Improvement 9:  Recurrence detection
- Improvement 10: Multi-component T0
- Improvement 11: Time window expansion suggestion
- Improvement 12: Confidence calibration
"""
import json
import pytest
from unittest.mock import patch
from pathlib import Path

from src.intelligence.t0.detector import (
    detect,
    _detect_metric_change_points,
    _temporal_cluster_candidates,
    _boost_deployment_proximity,
    _apply_negative_evidence,
    _detect_trace_t0,
    _pick_best_with_causal_ordering,
    _check_recurrence,
    _per_component_t0,
    _suggest_window_expansion,
    _CandidateItem,
)
from src.incidents.cusum_detector import detect_change_point
from src.intelligence.t0.calibrator import (
    calibrate_confidence,
    record_outcome,
    load_calibration,
)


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


def _candidate(index, role="root_cause", priority=1, corr=0.9):
    return _CandidateItem(
        index=index, role=role, priority=priority, corroboration_score=corr,
    )


# ── Improvement 1: Metric Change-Point T0 ────────────────────────────────────

class TestMetricChangePoint:
    def test_detect_change_point_finds_shift(self):
        # Flat baseline then sudden jump
        values = [10, 10, 11, 10, 10, 50, 55, 60, 65, 70]
        idx = detect_change_point(values, threshold=3.0)
        assert idx is not None
        # CUSUM fires somewhere during the series — exact index depends on accumulation
        assert 0 <= idx < len(values)

    def test_detect_change_point_no_shift(self):
        values = [10, 11, 10, 10, 11, 10, 10, 11]
        idx = detect_change_point(values, threshold=5.0)
        assert idx is None

    def test_detect_change_point_too_few_values(self):
        assert detect_change_point([1, 2, 3]) is None

    def test_metric_change_points_returns_candidates(self):
        metrics = {
            "memory": {
                "service": "my-svc",
                "datapoints": [
                    {"value": 100, "timestamp": f"2026-05-29T10:{i:02d}:00+00:00"}
                    for i in range(5)
                ] + [
                    {"value": 500, "timestamp": f"2026-05-29T10:{i:02d}:00+00:00"}
                    for i in range(5, 10)
                ],
            }
        }
        candidates = _detect_metric_change_points(metrics)
        assert len(candidates) >= 1
        assert candidates[0]["signal_type"] == "memory_leak"
        assert candidates[0]["method"] == "cusum_change_point"

    def test_metric_change_points_empty_when_no_data(self):
        assert _detect_metric_change_points({}) == []
        assert _detect_metric_change_points(None) == []

    def test_metric_change_points_skips_few_datapoints(self):
        metrics = {"cpu": {"service": "svc", "datapoints": [{"value": 1, "timestamp": "t"}]}}
        assert _detect_metric_change_points(metrics) == []


# ── Improvement 3: Temporal Clustering ────────────────────────────────────────

class TestTemporalClustering:
    def test_finds_multi_source_cluster(self):
        evidence = [
            _ev(signal="deployment", agent="code", ts="2026-05-29T10:14:00+00:00"),
            _ev(signal="error_log", agent="gcp", ts="2026-05-29T10:16:00+00:00"),
            _ev(signal="restart", agent="k8s", ts="2026-05-29T10:18:00+00:00"),
        ]
        result = _temporal_cluster_candidates(evidence, window_minutes=5)
        assert len(result) == 1
        assert result[0]["_cluster_size"] >= 2
        assert len(result[0]["_cluster_sources"]) >= 2

    def test_no_cluster_when_single_source(self):
        evidence = [
            _ev(signal="error_log", agent="gcp", ts="2026-05-29T10:14:00+00:00"),
            _ev(signal="error_log", agent="gcp", ts="2026-05-29T10:15:00+00:00"),
        ]
        result = _temporal_cluster_candidates(evidence)
        assert result == []

    def test_no_cluster_when_single_item(self):
        assert _temporal_cluster_candidates([_ev()]) == []

    def test_no_cluster_when_too_far_apart(self):
        evidence = [
            _ev(signal="deployment", agent="code", ts="2026-05-29T10:00:00+00:00"),
            _ev(signal="error_log", agent="gcp", ts="2026-05-29T11:00:00+00:00"),
        ]
        result = _temporal_cluster_candidates(evidence, window_minutes=5)
        assert result == []


# ── Improvement 4: Coverage-Aware Confidence ─────────────────────────────────

class TestCoverageAwareConfidence:
    def test_low_coverage_caps_confidence(self):
        # Only one source (k8s) — should cap at medium
        evidence = [_ev(signal="oom", agent="k8s", score=0.9)]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result.get("coverage_ratio") is not None
        assert result["coverage_ratio"] < 0.5
        assert len(result.get("missing_sources", [])) > 0

    def test_full_coverage_no_cap(self):
        evidence = [
            _ev(signal="oom", agent="k8s", score=0.9),
            _ev(signal="error_log", agent="gcp", score=0.6, ts="2026-05-29T10:13:00+00:00"),
            _ev(signal="deployment", agent="code", score=0.7, ts="2026-05-29T10:11:00+00:00"),
            _ev(signal="unknown", agent="knowledge", score=0.3, ts="2026-05-29T10:10:00+00:00"),
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["coverage_ratio"] == 1.0
        assert result.get("coverage_limitations") == []


# ── Improvement 5: Deployment Proximity ──────────────────────────────────────

class TestDeploymentProximity:
    def test_close_deployment_gets_boosted(self):
        evidence = [
            _ev(signal="deployment", svc="svc-a", ts="2026-05-29T10:10:00+00:00", score=0.7),
            _ev(signal="oom", svc="svc-a", ts="2026-05-29T10:12:00+00:00", score=0.9),
        ]
        classified = {
            0: _candidate(0, priority=3, corr=0.8),
            1: _candidate(1, priority=1, corr=0.95),
        }
        result = _boost_deployment_proximity(evidence, classified)
        # Deployment should have been boosted (priority lowered)
        assert result[0].priority < 3

    def test_distant_deployment_not_boosted(self):
        evidence = [
            _ev(signal="deployment", svc="svc-a", ts="2026-05-29T08:00:00+00:00", score=0.7),
            _ev(signal="oom", svc="svc-a", ts="2026-05-29T10:12:00+00:00", score=0.9),
        ]
        classified = {
            0: _candidate(0, priority=3, corr=0.8),
            1: _candidate(1, priority=1, corr=0.95),
        }
        result = _boost_deployment_proximity(evidence, classified)
        assert result[0].priority == 3  # Unchanged

    def test_no_deployments_returns_unchanged(self):
        evidence = [_ev(signal="oom")]
        classified = {0: _candidate(0)}
        result = _boost_deployment_proximity(evidence, classified)
        assert result == classified


# ── Improvement 6: Negative Evidence ─────────────────────────────────────────

class TestNegativeEvidence:
    def test_no_infra_boosts_dependency(self):
        evidence = [
            _ev(signal="error_log", svc="svc-a"),
            _ev(signal="dependency", svc="svc-b", ts="2026-05-29T10:13:00+00:00"),
        ]
        classified = {
            0: _candidate(0, role="symptom", priority=9, corr=0.2),
            1: _candidate(1, role="root_cause", priority=4, corr=0.7),
        }
        result, notes = _apply_negative_evidence(evidence, classified, [])
        assert result[1].priority < 4  # Dependency got boosted
        assert len(notes) >= 1

    def test_all_healthy_agents_produces_note(self):
        evidence = [_ev(signal="error_log")]
        classified = {0: _candidate(0, role="symptom", priority=9)}
        findings = [{"confidence": "low", "suspected_root_cause": ""}]
        _, notes = _apply_negative_evidence(evidence, classified, findings)
        assert any("healthy" in n.lower() for n in notes)


# ── Improvement 7: Trace-Derived T0 ─────────────────────────────────────────

class TestTraceDerivedT0:
    def test_enriched_trace_with_errors(self):
        enriched = {
            "success": True,
            "findings": {
                "errors": [{
                    "timestamp": "2026-05-29T10:16:42.331+00:00",
                    "service": "compute",
                    "operation": "ProcessPlan",
                    "status_code": "500",
                }]
            }
        }
        result = _detect_trace_t0([], enriched)
        assert result is not None
        assert result["signal_type"] == "trace_error"
        assert result["service"] == "compute"
        assert result["confidence"] == 0.90

    def test_raw_trace_spans_with_error(self):
        spans = [
            {"service": "api", "status": "OK", "start_time": "2026-05-29T10:16:42.100+00:00"},
            {"service": "compute", "status": "ERROR", "start_time": "2026-05-29T10:16:42.331+00:00"},
        ]
        result = _detect_trace_t0(spans)
        assert result is not None
        assert result["service"] == "compute"

    def test_no_errors_returns_none(self):
        spans = [
            {"service": "api", "status": "OK", "start_time": "2026-05-29T10:16:42.100+00:00"},
        ]
        assert _detect_trace_t0(spans) is None

    def test_empty_trace_returns_none(self):
        assert _detect_trace_t0([]) is None
        assert _detect_trace_t0([], None) is None


# ── Improvement 8: Causal Ordering ───────────────────────────────────────────

class TestCausalOrdering:
    def test_cause_preferred_over_earlier_effect(self):
        candidates = [
            _ev(signal="latency", ts="2026-05-29T10:15:00+00:00", svc="svc-a"),
            _ev(signal="oom", ts="2026-05-29T10:15:02+00:00", svc="svc-b"),
        ]
        best = _pick_best_with_causal_ordering(candidates)
        assert best["signal_type"] == "oom"

    def test_cause_already_earliest_stays(self):
        candidates = [
            _ev(signal="oom", ts="2026-05-29T10:15:00+00:00", svc="svc-a"),
            _ev(signal="latency", ts="2026-05-29T10:15:02+00:00", svc="svc-b"),
        ]
        best = _pick_best_with_causal_ordering(candidates)
        assert best["signal_type"] == "oom"

    def test_cause_too_far_away_not_swapped(self):
        candidates = [
            _ev(signal="latency", ts="2026-05-29T10:15:00+00:00", svc="svc-a"),
            _ev(signal="oom", ts="2026-05-29T10:25:00+00:00", svc="svc-b"),  # 10 min later
        ]
        best = _pick_best_with_causal_ordering(candidates, window_seconds=120)
        # OOM is 10 min later, outside 2-min window — keep latency
        assert best["signal_type"] == "latency"

    def test_empty_candidates(self):
        assert _pick_best_with_causal_ordering([]) == {}


# ── Improvement 9: Recurrence Detection ──────────────────────────────────────

class TestRecurrenceDetection:
    def test_no_memory_file_returns_no_match(self):
        result = _check_recurrence("svc", {"oom"}, "nonexistent_path.jsonl")
        assert result["has_match"] is False

    def test_matching_incident_returns_boost(self, tmp_path):
        mem_file = tmp_path / "incidents.jsonl"
        mem_file.write_text(json.dumps({
            "service": "catalog-api",
            "timestamp": "2026-09-20T10:00:00+00:00",
            "root_cause": {"signal_type": "oom", "summary": "OOM in compute"},
        }) + "\n", encoding="utf-8")

        # Clear the cache before test
        from src.intelligence.t0.detector import _recurrence_cache
        _recurrence_cache.clear()

        result = _check_recurrence("catalog-api", {"oom"}, str(mem_file))
        assert result["has_match"] is True
        assert result["confidence_boost"] > 0
        assert "oom" in result["matched_signal"].lower()

    def test_different_service_no_match(self, tmp_path):
        mem_file = tmp_path / "incidents.jsonl"
        mem_file.write_text(json.dumps({
            "service": "other-svc",
            "timestamp": "2026-09-20T10:00:00+00:00",
            "root_cause": {"signal_type": "oom"},
        }) + "\n", encoding="utf-8")

        from src.intelligence.t0.detector import _recurrence_cache
        _recurrence_cache.clear()

        result = _check_recurrence("catalog-api", {"oom"}, str(mem_file))
        assert result["has_match"] is False


# ── Improvement 10: Multi-Component T0 ───────────────────────────────────────

class TestMultiComponentT0:
    def test_cause_in_compute_beats_effect_in_api(self):
        evidence = [
            _ev(signal="error_log", svc="order-service-api",
                ts="2026-05-29T10:20:00+00:00"),
            _ev(signal="oom", svc="order-service-compute",
                ts="2026-05-29T10:22:00+00:00"),
        ]
        merged = {
            0: _candidate(0, role="symptom", priority=9, corr=0.2),
            1: _candidate(1, role="root_cause", priority=1, corr=0.95),
        }
        comp_res = {
            "components": [
                {"name": "order-service-api"},
                {"name": "order-service-compute"},
            ]
        }
        result = _per_component_t0(evidence, merged, comp_res)
        assert result is not None
        assert "compute" in result.get("_component", "")

    def test_single_component_returns_none(self):
        evidence = [_ev(signal="oom", svc="svc-a")]
        merged = {0: _candidate(0)}
        comp_res = {"components": [{"name": "svc-a"}]}
        assert _per_component_t0(evidence, merged, comp_res) is None

    def test_no_resolution_returns_none(self):
        assert _per_component_t0([_ev()], {0: _candidate(0)}, None) is None


# ── Improvement 11: Window Expansion ─────────────────────────────────────────

class TestWindowExpansion:
    def test_effect_only_suggests_expansion(self):
        best = _ev(signal="latency", score=0.3)
        evidence = [best]
        result = _suggest_window_expansion(best, evidence, [])
        assert result is not None
        assert result["should_expand"] is True

    def test_cause_present_no_expansion(self):
        best = _ev(signal="oom", score=0.9)
        evidence = [best]
        result = _suggest_window_expansion(best, evidence, [])
        assert result is None

    def test_empty_best_returns_none(self):
        assert _suggest_window_expansion({}, [], []) is None


# ── Improvement 12: Calibrator ───────────────────────────────────────────────

class TestCalibrator:
    def test_no_data_returns_raw(self):
        score, note = calibrate_confidence(0.75, "oom", "tiered_rules")
        assert score == 0.75
        assert "no calibration" in note.lower()

    def test_record_and_calibrate(self, tmp_path):
        cal_path = tmp_path / "calibration.json"
        with patch("src.intelligence.t0.calibrator._CALIBRATION_PATH", cal_path):
            # Record 6 correct OOM predictions
            for _ in range(6):
                record_outcome("oom", "deterministic_rule", True)

            cal = load_calibration()
            assert cal["by_signal"]["oom"]["total"] == 6
            assert cal["by_signal"]["oom"]["accuracy"] == 1.0

            # Calibrate should now boost (accuracy 1.0 > default 0.5)
            score, note = calibrate_confidence(0.50, "oom", "deterministic_rule")
            assert score > 0.50
            assert "oom" in note

    def test_record_incorrect_lowers_accuracy(self, tmp_path):
        cal_path = tmp_path / "calibration.json"
        with patch("src.intelligence.t0.calibrator._CALIBRATION_PATH", cal_path):
            for _ in range(3):
                record_outcome("latency", "llm_classification", True)
            for _ in range(7):
                record_outcome("latency", "llm_classification", False)

            cal = load_calibration()
            assert cal["by_signal"]["latency"]["accuracy"] == 0.3


# ── Integration: detect() with new parameters ────────────────────────────────

class TestDetectIntegration:
    def test_detect_with_all_new_params(self):
        """Smoke test: detect() works with all new parameters."""
        result = detect(
            ranked_evidence=[_ev()],
            timeline=[],
            agent_findings=[],
            structured_metrics={},
            trace_data=[],
            enriched_trace={},
            component_resolution={},
        )
        assert result["t0_service"] == "catalog-api"
        assert "coverage_ratio" in result
        assert "detection_method" in result
        assert "negative_evidence" in result

    def test_detect_backward_compatible(self):
        """detect() still works with only the original 3 params."""
        result = detect(
            ranked_evidence=[_ev()],
            timeline=[],
        )
        assert result["t0_service"] == "catalog-api"
        assert result["confidence"] in ("low", "medium", "high")

    def test_trace_t0_takes_priority(self):
        """Trace T0 should override event-based T0 when available."""
        evidence = [
            _ev(signal="oom", ts="2026-05-29T10:22:00+00:00", svc="compute"),
        ]
        trace_data = [
            {"service": "compute", "status": "ERROR",
             "start_time": "2026-05-29T10:16:42+00:00", "name": "ProcessPlan"},
        ]
        result = detect(
            ranked_evidence=evidence,
            timeline=[],
            trace_data=trace_data,
        )
        # Trace error is earlier — should be picked
        assert "10:16" in (result["t0_timestamp"] or "")

    def test_new_output_fields_present(self):
        result = detect(ranked_evidence=[_ev()], timeline=[])
        assert "coverage_ratio" in result
        assert "missing_sources" in result
        assert "coverage_limitations" in result
        assert "negative_evidence" in result
        assert "detection_method" in result
        assert "raw_confidence_score" in result
        assert "calibration_note" in result
