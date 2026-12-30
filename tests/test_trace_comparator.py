"""
Tests for Step 22 — Golden Trace Comparison.

Covers:
- FlowStep schema (all fields, defaults, from_dict/to_dict)
- FlowGoldenTrace schema (all fields, from_dict/to_dict, roundtrip)
- compare(): matched when traces align
- compare(): missing required service → high confidence
- compare(): missing optional service → not in missing_services
- compare(): latency regression >= 2x → medium confidence
- compare(): latency regression >= 5x → high confidence
- compare(): first failed hop detected (error/timeout status)
- compare(): extra services in current trace
- compare(): no golden trace → matched=True, skipped
- compare(): empty current hops → matched=True
- compare(): multiple deviations combined
- compare(): sub-10ms latency ignored (noise filter)
- TraceComparison output contract (all required fields)
- to_evidence_items(): matched trace → empty list
- to_evidence_items(): missing service → trace evidence item
- to_evidence_items(): latency regression → trace evidence item
- to_evidence_items(): failed hop → trace evidence item
- to_evidence_items(): evidence item has required fields
- to_evidence_items(): evidence item signal_type = "trace"
- to_evidence_items(): error severity for missing/failed
- trace_comparison_node: no golden trace → empty comparison, no-op
- trace_comparison_node: with trace hops → injects evidence
- trace_comparison_node: appends to existing ranked_evidence
- trace_comparison_node: empty state does not crash
- IncidentState has trace_comparison field
"""
import pytest
from src.intelligence.service_intelligence.golden_trace import (
    FlowStep, FlowGoldenTrace,
)
from src.intelligence.trace.trace_comparator import (
    compare, to_evidence_items, TraceComparison,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _golden(service: str = "svc-a", flow: str = "main", steps: list | None = None) -> FlowGoldenTrace:
    if steps is None:
        steps = [
            FlowStep(service="svc-a",   operation="POST /api", expected_latency_ms=50.0,  required=True),
            FlowStep(service="catalog-api", operation="GET /plan", expected_latency_ms=100.0, required=True),
            FlowStep(service="postgres", operation="SELECT",   expected_latency_ms=20.0,  required=True),
        ]
    return FlowGoldenTrace(service=service, flow_name=flow, normal_sequence=steps)


def _hop(service: str, latency_ms: float = 50.0, status: str = "ok", error: str = "") -> dict:
    return {"service": service, "operation": "", "latency_ms": latency_ms,
            "status": status, "error": error, "timestamp": "2024-01-01T10:00:00Z"}


def _happy_hops() -> list[dict]:
    return [
        _hop("svc-a",    latency_ms=45.0),
        _hop("catalog-api",  latency_ms=95.0),
        _hop("postgres", latency_ms=18.0),
    ]


# ── FlowStep schema ───────────────────────────────────────────────────────────

class TestFlowStepSchema:
    def test_all_fields(self):
        s = FlowStep(service="svc-a")
        for f in ("service", "operation", "expected_latency_ms", "required"):
            assert hasattr(s, f)

    def test_defaults(self):
        s = FlowStep(service="svc-a")
        assert s.operation == ""
        assert s.expected_latency_ms == 0.0
        assert s.required is True

    def test_to_dict_roundtrip(self):
        s = FlowStep(service="catalog-api", operation="GET /plan", expected_latency_ms=100.0, required=False)
        d = s.to_dict()
        s2 = FlowStep.from_dict(d)
        assert s2.service == "catalog-api"
        assert s2.expected_latency_ms == 100.0
        assert s2.required is False


# ── FlowGoldenTrace schema ────────────────────────────────────────────────────

class TestFlowGoldenTraceSchema:
    def test_all_fields(self):
        g = FlowGoldenTrace(service="svc-a")
        for f in ("service", "flow_name", "normal_sequence", "captured_at", "notes"):
            assert hasattr(g, f)

    def test_defaults(self):
        g = FlowGoldenTrace(service="svc-a")
        assert g.flow_name == ""
        assert g.normal_sequence == []

    def test_to_dict_roundtrip(self):
        g = _golden()
        d = g.to_dict()
        g2 = FlowGoldenTrace.from_dict(d)
        assert g2.service == "svc-a"
        assert len(g2.normal_sequence) == 3
        assert g2.normal_sequence[1].service == "catalog-api"

    def test_normal_sequence_steps_preserved(self):
        g = _golden()
        d = g.to_dict()
        assert len(d["normal_sequence"]) == 3
        assert d["normal_sequence"][0]["service"] == "svc-a"


# ── TraceComparison output contract ──────────────────────────────────────────

class TestTraceComparisonContract:
    def test_all_required_fields(self):
        result = compare(_golden(), _happy_hops())
        for f in ("matched", "missing_services", "extra_services",
                  "latency_regressions", "failed_service", "first_failed_hop",
                  "confidence", "deviation_summary"):
            assert f in result.to_dict(), f"missing: {f}"

    def test_matched_is_bool(self):
        result = compare(_golden(), _happy_hops())
        assert isinstance(result.matched, bool)

    def test_missing_services_is_list(self):
        result = compare(_golden(), _happy_hops())
        assert isinstance(result.missing_services, list)

    def test_confidence_is_valid(self):
        result = compare(_golden(), _happy_hops())
        assert result.confidence in ("low", "medium", "high")

    def test_deviation_summary_is_string(self):
        result = compare(_golden(), _happy_hops())
        assert isinstance(result.deviation_summary, str)
        assert len(result.deviation_summary) > 0


# ── compare(): happy path ─────────────────────────────────────────────────────

class TestCompareHappyPath:
    def test_matched_when_all_hops_present_and_ok(self):
        result = compare(_golden(), _happy_hops())
        assert result.matched is True
        assert result.missing_services == []
        assert result.failed_service == ""
        assert result.confidence == "low"

    def test_no_regressions_within_baseline(self):
        result = compare(_golden(), _happy_hops())
        assert result.latency_regressions == []

    def test_summary_mentions_match(self):
        result = compare(_golden(), _happy_hops())
        assert "match" in result.deviation_summary.lower()


# ── compare(): missing services ───────────────────────────────────────────────

class TestCompareMissingServices:
    def test_missing_required_service_detected(self):
        hops = [_hop("svc-a"), _hop("postgres")]  # catalog-api missing
        result = compare(_golden(), hops)
        assert "catalog-api" in result.missing_services

    def test_missing_required_service_high_confidence(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        assert result.confidence == "high"

    def test_missing_required_service_not_matched(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        assert result.matched is False

    def test_missing_optional_service_not_in_missing(self):
        steps = [
            FlowStep(service="svc-a",   expected_latency_ms=50.0, required=True),
            FlowStep(service="optional", expected_latency_ms=30.0, required=False),
        ]
        golden = _golden(steps=steps)
        hops = [_hop("svc-a")]  # optional missing
        result = compare(golden, hops)
        assert "optional" not in result.missing_services

    def test_summary_mentions_missing_service(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        assert "catalog-api" in result.deviation_summary


# ── compare(): latency regressions ───────────────────────────────────────────

class TestCompareLatencyRegressions:
    def test_2x_regression_detected(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=210.0),  # 2.1x above 100ms baseline
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        assert len(result.latency_regressions) >= 1
        reg = next(r for r in result.latency_regressions if r["service"] == "catalog-api")
        assert reg["ratio"] >= 2.0

    def test_2x_regression_medium_confidence(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=210.0),
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        assert result.confidence in ("medium", "high")

    def test_5x_regression_high_confidence(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=600.0),  # 6x above 100ms baseline
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        assert result.confidence == "high"

    def test_regression_ratio_correct(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=300.0),  # 3x
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        reg = next(r for r in result.latency_regressions if r["service"] == "catalog-api")
        assert abs(reg["ratio"] - 3.0) < 0.1

    def test_sub_10ms_latency_ignored(self):
        steps = [FlowStep(service="svc-a", expected_latency_ms=5.0, required=True)]
        golden = _golden(steps=steps)
        hops = [_hop("svc-a", latency_ms=50.0)]  # 10x but baseline < 10ms
        result = compare(golden, hops)
        assert result.latency_regressions == []

    def test_no_regression_within_2x(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=180.0),  # 1.8x — below threshold
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        pdp_regs = [r for r in result.latency_regressions if r["service"] == "catalog-api"]
        assert pdp_regs == []

    def test_summary_mentions_regression(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=600.0),
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        assert "catalog-api" in result.deviation_summary
        assert "ms" in result.deviation_summary


# ── compare(): failed hops ────────────────────────────────────────────────────

class TestCompareFailedHops:
    def test_error_status_detected(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=95.0, status="error", error="connection refused"),
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        assert result.failed_service == "catalog-api"
        assert result.first_failed_hop == "catalog-api"

    def test_timeout_status_detected(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=5000.0, status="timeout"),
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        assert result.failed_service == "catalog-api"

    def test_first_failed_hop_in_sequence_order(self):
        """First failure in golden sequence order, not current trace order."""
        hops = [
            _hop("postgres", latency_ms=18.0, status="error"),  # listed first in current
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=95.0, status="error"),
        ]
        result = compare(_golden(), hops)
        # catalog-api comes before postgres in golden sequence
        assert result.failed_service == "catalog-api"

    def test_failed_hop_high_confidence(self):
        hops = [
            _hop("svc-a",   latency_ms=45.0),
            _hop("catalog-api", latency_ms=95.0, status="error"),
        ]
        result = compare(_golden(), hops)
        assert result.confidence == "high"

    def test_failed_hop_not_matched(self):
        hops = [
            _hop("svc-a",   latency_ms=45.0),
            _hop("catalog-api", latency_ms=95.0, status="error"),
        ]
        result = compare(_golden(), hops)
        assert result.matched is False


# ── compare(): extra services ─────────────────────────────────────────────────

class TestCompareExtraServices:
    def test_extra_service_detected(self):
        hops = _happy_hops() + [_hop("new-svc")]
        result = compare(_golden(), hops)
        assert "new-svc" in result.extra_services

    def test_extra_service_does_not_affect_matched_alone(self):
        """Extra services alone don't make matched=False (no required missing)."""
        hops = _happy_hops() + [_hop("new-svc")]
        result = compare(_golden(), hops)
        # matched depends on missing/failed/regressions, not extra
        assert result.missing_services == []
        assert result.failed_service == ""


# ── compare(): edge cases ─────────────────────────────────────────────────────

class TestCompareEdgeCases:
    def test_no_golden_trace_returns_matched(self):
        empty_golden = FlowGoldenTrace(service="svc-a", normal_sequence=[])
        result = compare(empty_golden, _happy_hops())
        assert result.matched is True

    def test_empty_current_hops(self):
        result = compare(_golden(), [])
        # All required services are missing
        assert result.missing_services == ["svc-a", "catalog-api", "postgres"]
        assert result.confidence == "high"

    def test_multiple_deviations_combined(self):
        hops = [
            _hop("svc-a",   latency_ms=45.0),
            _hop("catalog-api", latency_ms=600.0, status="error"),
            # postgres missing
        ]
        result = compare(_golden(), hops)
        assert result.failed_service == "catalog-api"
        assert "postgres" in result.missing_services
        assert result.confidence == "high"


# ── to_evidence_items() ───────────────────────────────────────────────────────

class TestToEvidenceItems:
    def test_matched_trace_returns_empty(self):
        result = compare(_golden(), _happy_hops())
        items = to_evidence_items(result)
        assert items == []

    def test_missing_service_produces_evidence(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        items = to_evidence_items(result, reported_service="svc-a")
        assert len(items) >= 1
        assert any("catalog-api" in item["summary"] for item in items)

    def test_latency_regression_produces_evidence(self):
        hops = [
            _hop("svc-a",    latency_ms=45.0),
            _hop("catalog-api",  latency_ms=600.0),
            _hop("postgres", latency_ms=18.0),
        ]
        result = compare(_golden(), hops)
        items = to_evidence_items(result)
        assert any("catalog-api" in item["summary"] and "ms" in item["summary"] for item in items)

    def test_failed_hop_produces_evidence(self):
        hops = [
            _hop("svc-a",   latency_ms=45.0),
            _hop("catalog-api", latency_ms=95.0, status="error"),
        ]
        result = compare(_golden(), hops)
        items = to_evidence_items(result)
        assert any("catalog-api" in item["summary"] for item in items)

    def test_evidence_item_has_required_fields(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        items = to_evidence_items(result, reported_service="svc-a")
        for item in items:
            for f in ("source", "agent", "service", "signal_type", "severity",
                      "summary", "confidence", "evidence_role"):
                assert f in item, f"missing field: {f}"

    def test_evidence_signal_type_is_trace(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        items = to_evidence_items(result)
        for item in items:
            assert item["signal_type"] == "trace"

    def test_evidence_source_is_golden_trace_comparison(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        items = to_evidence_items(result)
        for item in items:
            assert item["source"] == "golden_trace_comparison"

    def test_missing_service_evidence_is_error_severity(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        items = to_evidence_items(result)
        missing_items = [i for i in items if "missing" in i["summary"].lower()]
        for item in missing_items:
            assert item["severity"] == "error"

    def test_confidence_propagated_to_evidence(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        items = to_evidence_items(result)
        for item in items:
            assert 0.0 < item["confidence"] <= 1.0

    def test_timestamp_propagated(self):
        hops = [_hop("svc-a"), _hop("postgres")]
        result = compare(_golden(), hops)
        items = to_evidence_items(result, timestamp="2024-01-01T10:00:00Z")
        for item in items:
            assert item["timestamp"] == "2024-01-01T10:00:00Z"


# ── trace_comparison_node ─────────────────────────────────────────────────────

class TestTraceComparisonNode:
    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.trace_comparison_node import trace_comparison_node
        result = trace_comparison_node({})
        assert "trace_comparison" in result

    def test_no_golden_trace_returns_empty_comparison(self):
        from src.graph.nodes.trace_comparison_node import trace_comparison_node
        state = {
            "canonical_service_name": "nonexistent-service-xyz",
            "gcp_findings": {},
        }
        result = trace_comparison_node(state)
        assert result["trace_comparison"]["matched"] is True

    def test_no_trace_hops_returns_empty_comparison(self):
        from src.graph.nodes.trace_comparison_node import trace_comparison_node
        state = {
            "canonical_service_name": "svc-a",
            "gcp_findings": {"evidence": []},
        }
        result = trace_comparison_node(state)
        assert "trace_comparison" in result

    def test_with_trace_hops_injects_evidence(self, monkeypatch):
        from src.graph.nodes import trace_comparison_node as mod
        golden = _golden()
        monkeypatch.setattr(mod, "get_flow_golden_trace", lambda svc, **kw: golden)

        hops = [
            {"service": "svc-a",   "latency_ms": 45.0, "status": "ok"},
            {"service": "catalog-api", "latency_ms": 95.0, "status": "error"},
        ]
        state = {
            "canonical_service_name": "svc-a",
            "gcp_findings": {"trace_hops": hops},
            "ranked_evidence": [],
            "t0_candidate": {"t0_timestamp": "2024-01-01T10:00:00Z"},
        }
        result = mod.trace_comparison_node(state)
        assert result["trace_comparison"]["failed_service"] == "catalog-api"
        assert len(result["ranked_evidence"]) >= 1

    def test_appends_to_existing_ranked_evidence(self, monkeypatch):
        from src.graph.nodes import trace_comparison_node as mod
        golden = _golden()
        monkeypatch.setattr(mod, "get_flow_golden_trace", lambda svc, **kw: golden)

        existing_ev = [{"signal_type": "oom", "service": "svc-a", "summary": "OOM"}]
        hops = [{"service": "svc-a", "latency_ms": 45.0, "status": "ok"}]
        # postgres missing → will inject evidence
        state = {
            "canonical_service_name": "svc-a",
            "gcp_findings": {"trace_hops": hops},
            "ranked_evidence": existing_ev,
            "t0_candidate": {},
        }
        result = mod.trace_comparison_node(state)
        # Existing evidence must still be present
        summaries = [e.get("summary", "") for e in result["ranked_evidence"]]
        assert any("OOM" in s for s in summaries)

    def test_writes_trace_comparison_to_state(self, monkeypatch):
        from src.graph.nodes import trace_comparison_node as mod
        golden = _golden()
        monkeypatch.setattr(mod, "get_flow_golden_trace", lambda svc, **kw: golden)

        hops = [{"service": "svc-a", "latency_ms": 45.0, "status": "ok"}]
        state = {
            "canonical_service_name": "svc-a",
            "gcp_findings": {"trace_hops": hops},
            "ranked_evidence": [],
            "t0_candidate": {},
        }
        result = mod.trace_comparison_node(state)
        tc = result["trace_comparison"]
        for f in ("matched", "missing_services", "extra_services",
                  "latency_regressions", "failed_service", "confidence"):
            assert f in tc, f"missing: {f}"


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_trace_comparison_in_state(self):
        from src.state.incident_state import IncidentState
        assert "trace_comparison" in IncidentState.__annotations__
