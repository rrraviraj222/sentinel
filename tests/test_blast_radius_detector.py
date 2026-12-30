"""
Tests for Step 28 — Blast Radius Detection.

Covers:
- detect() output contract (all required fields)
- affected_services: root service always included
- affected_services: BFS over dependency graph
- affected_services: from related incidents
- affected_services: from ranked evidence
- affected_services: from active alerts
- affected_services: from trace failures
- downstream_depth: correct BFS depth
- critical_services: gateway patterns → critical
- critical_services: shared dep patterns (db/cache/auth) → critical
- critical_services: normal service → not critical
- affected_flows: inferred from service names
- affected_flows: inferred from evidence summaries
- Severity CRITICAL: gateway in blast radius
- Severity HIGH: shared dependency (db/cache) in blast radius
- Severity HIGH: 3+ services affected
- Severity HIGH: 2+ flows affected
- Severity MEDIUM: 2 services affected
- Severity MEDIUM: downstream error evidence
- Severity LOW: only root service
- Severity LOW: single downstream
- Confidence HIGH: dep graph + traces
- Confidence MEDIUM: dep graph only
- Confidence MEDIUM: traces only
- Confidence LOW: evidence only
- rca_note mentions root service and affected services
- rca_note mentions severity
- BFS respects max depth (no infinite loops)
- BFS handles cycles in dependency graph
- blast_radius_detector_node: writes blast_radius_result
- blast_radius_detector_node: empty state does not crash
- blast_radius_detector_node: extracts trace failures from trace_comparison
- IncidentState has blast_radius_result field
"""
import pytest
from src.intelligence.blast_radius.detector import detect


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _dep_graph(*edges: tuple[str, str]) -> dict:
    return {"edges": [{"from": f, "to": t, "stale": False} for f, t in edges]}


def _ev(service: str, role: str = "root_cause", signal: str = "oom") -> dict:
    return {"service": service, "signal_type": signal, "evidence_role": role,
            "confidence": 0.8, "summary": f"{signal} in {service}"}


def _alert(service: str) -> dict:
    return {"alert_id": f"A-{service}", "service": service, "signal": "oom",
            "timestamp": "2024-01-01T10:00:00Z"}


def _related(service: str, root: str) -> dict:
    return {"incident_id": "INC-001", "service": service, "root_service": root,
            "t0_signal": "oom", "correlation_score": 0.7}


def _trace_failure(service: str) -> dict:
    return {"service": service, "status": "error"}


# ── Output contract ───────────────────────────────────────────────────────────

class TestOutputContract:
    def test_all_required_fields(self):
        result = detect("svc-a")
        for f in ("root_service", "affected_services", "affected_flows",
                  "severity", "reason", "confidence", "rca_note",
                  "downstream_depth", "critical_services"):
            assert f in result, f"missing: {f}"

    def test_affected_services_is_list(self):
        result = detect("svc-a")
        assert isinstance(result["affected_services"], list)

    def test_affected_flows_is_list(self):
        result = detect("svc-a")
        assert isinstance(result["affected_flows"], list)

    def test_severity_is_valid(self):
        result = detect("svc-a")
        assert result["severity"] in ("low", "medium", "high", "critical")

    def test_confidence_is_valid(self):
        result = detect("svc-a")
        assert result["confidence"] in ("low", "medium", "high")

    def test_root_service_in_affected(self):
        result = detect("catalog-api")
        assert "catalog-api" in result["affected_services"]

    def test_empty_root_service(self):
        result = detect("")
        assert result["severity"] in ("low", "medium", "high", "critical")


# ── Affected service discovery ────────────────────────────────────────────────

class TestAffectedServiceDiscovery:
    def test_bfs_direct_downstream(self):
        graph = _dep_graph(("catalog-api", "postgres"), ("catalog-api", "redis"))
        result = detect("catalog-api", dependency_graph=graph)
        assert "postgres" in result["affected_services"]
        assert "redis" in result["affected_services"]

    def test_bfs_indirect_downstream(self):
        graph = _dep_graph(("svc-a", "catalog-api"), ("catalog-api", "postgres"))
        result = detect("svc-a", dependency_graph=graph)
        assert "catalog-api" in result["affected_services"]
        assert "postgres" in result["affected_services"]

    def test_from_related_incidents(self):
        related = [_related("svc-b", "catalog-api")]
        result = detect("svc-a", related_incidents=related)
        assert "svc-b" in result["affected_services"]
        assert "catalog-api" in result["affected_services"]

    def test_from_ranked_evidence(self):
        evidence = [_ev("downstream-svc", role="symptom")]
        result = detect("svc-a", ranked_evidence=evidence)
        assert "downstream-svc" in result["affected_services"]

    def test_from_active_alerts(self):
        alerts = [_alert("alert-svc")]
        result = detect("svc-a", active_alerts=alerts)
        assert "alert-svc" in result["affected_services"]

    def test_from_trace_failures(self):
        traces = [_trace_failure("trace-svc")]
        result = detect("svc-a", trace_failures=traces)
        assert "trace-svc" in result["affected_services"]

    def test_stale_edges_ignored(self):
        graph = {"edges": [{"from": "svc-a", "to": "stale-svc", "stale": True}]}
        result = detect("svc-a", dependency_graph=graph)
        assert "stale-svc" not in result["affected_services"]

    def test_downstream_depth_correct(self):
        graph = _dep_graph(("svc-a", "svc-b"), ("svc-b", "svc-c"))
        result = detect("svc-a", dependency_graph=graph)
        assert result["downstream_depth"] >= 2

    def test_bfs_handles_cycle(self):
        # svc-a → svc-b → svc-a (cycle)
        graph = _dep_graph(("svc-a", "svc-b"), ("svc-b", "svc-a"))
        result = detect("svc-a", dependency_graph=graph)
        # Should not infinite loop
        assert isinstance(result["affected_services"], list)


# ── Critical service classification ──────────────────────────────────────────

class TestCriticalServices:
    def test_gateway_is_critical(self):
        graph = _dep_graph(("svc-a", "api-gateway"))
        result = detect("svc-a", dependency_graph=graph)
        assert "api-gateway" in result["critical_services"]

    def test_postgres_is_critical(self):
        graph = _dep_graph(("svc-a", "postgres"))
        result = detect("svc-a", dependency_graph=graph)
        assert "postgres" in result["critical_services"]

    def test_redis_is_critical(self):
        graph = _dep_graph(("svc-a", "redis"))
        result = detect("svc-a", dependency_graph=graph)
        assert "redis" in result["critical_services"]

    def test_auth_service_is_critical(self):
        graph = _dep_graph(("svc-a", "auth-service"))
        result = detect("svc-a", dependency_graph=graph)
        assert "auth-service" in result["critical_services"]

    def test_normal_service_not_critical(self):
        graph = _dep_graph(("svc-a", "plan-service"))
        result = detect("svc-a", dependency_graph=graph)
        assert "plan-service" not in result["critical_services"]


# ── Affected flows ────────────────────────────────────────────────────────────

class TestAffectedFlows:
    def test_flow_from_service_name(self):
        graph = _dep_graph(("svc-a", "order-service"))
        result = detect("svc-a", dependency_graph=graph)
        assert any("plan" in f for f in result["affected_flows"])

    def test_flow_from_evidence_summary(self):
        evidence = [{"service": "svc-a", "signal_type": "oom",
                     "summary": "payment processing failed", "evidence_role": "root_cause",
                     "confidence": 0.9}]
        result = detect("svc-a", ranked_evidence=evidence)
        assert any("payment" in f for f in result["affected_flows"])

    def test_multiple_flows_detected(self):
        graph = _dep_graph(("svc-a", "plan-service"), ("svc-a", "audience-service"))
        result = detect("svc-a", dependency_graph=graph)
        assert len(result["affected_flows"]) >= 2

    def test_no_flows_when_no_keywords(self):
        result = detect("xyz-service")
        assert result["affected_flows"] == []


# ── Severity classification ───────────────────────────────────────────────────

class TestSeverityClassification:
    def test_critical_when_gateway_in_blast_radius(self):
        graph = _dep_graph(("svc-a", "api-gateway"))
        result = detect("svc-a", dependency_graph=graph)
        assert result["severity"] == "critical"
        assert "gateway" in result["reason"].lower() or "api-gateway" in result["reason"]

    def test_critical_when_ingress_in_blast_radius(self):
        graph = _dep_graph(("svc-a", "ingress-controller"))
        result = detect("svc-a", dependency_graph=graph)
        assert result["severity"] == "critical"

    def test_high_when_shared_dep_in_blast_radius(self):
        graph = _dep_graph(("svc-a", "postgres"))
        result = detect("svc-a", dependency_graph=graph)
        assert result["severity"] in ("high", "critical")

    def test_high_when_three_or_more_services(self):
        graph = _dep_graph(("svc-a", "svc-b"), ("svc-a", "svc-c"))
        result = detect("svc-a", dependency_graph=graph)
        # svc-a + svc-b + svc-c = 3 services
        assert result["severity"] in ("high", "critical")

    def test_high_when_two_flows(self):
        graph = _dep_graph(("svc-a", "plan-service"), ("svc-a", "audience-service"))
        result = detect("svc-a", dependency_graph=graph)
        assert result["severity"] in ("high", "critical")

    def test_medium_when_two_services(self):
        graph = _dep_graph(("svc-a", "svc-b"))
        result = detect("svc-a", dependency_graph=graph)
        # svc-a + svc-b = 2 services, no critical
        assert result["severity"] in ("medium", "high", "critical")

    def test_medium_when_downstream_error_evidence(self):
        evidence = [
            _ev("svc-a", role="root_cause"),
            _ev("svc-b", role="symptom"),
        ]
        result = detect("svc-a", ranked_evidence=evidence)
        assert result["severity"] in ("medium", "high", "critical")

    def test_low_when_only_root_service(self):
        result = detect("svc-a")
        assert result["severity"] == "low"

    def test_reason_is_non_empty(self):
        result = detect("svc-a")
        assert len(result["reason"]) > 0


# ── Confidence scoring ────────────────────────────────────────────────────────

class TestConfidenceScoring:
    def test_high_when_dep_graph_and_traces(self):
        graph = _dep_graph(("svc-a", "svc-b"))
        traces = [_trace_failure("svc-b")]
        result = detect("svc-a", dependency_graph=graph, trace_failures=traces)
        assert result["confidence"] == "high"

    def test_medium_when_dep_graph_only(self):
        graph = _dep_graph(("svc-a", "svc-b"))
        result = detect("svc-a", dependency_graph=graph)
        assert result["confidence"] in ("medium", "high")

    def test_medium_when_traces_only(self):
        traces = [_trace_failure("svc-b")]
        result = detect("svc-a", trace_failures=traces)
        assert result["confidence"] in ("medium", "high")

    def test_low_when_evidence_only(self):
        evidence = [_ev("svc-a")]
        result = detect("svc-a", ranked_evidence=evidence)
        assert result["confidence"] in ("low", "medium")


# ── RCA note ──────────────────────────────────────────────────────────────────

class TestRCANote:
    def test_rca_note_mentions_severity(self):
        graph = _dep_graph(("svc-a", "svc-b"), ("svc-a", "svc-c"))
        result = detect("svc-a", dependency_graph=graph)
        assert result["severity"] in result["rca_note"]

    def test_rca_note_mentions_root_service(self):
        graph = _dep_graph(("catalog-api", "svc-b"))
        result = detect("catalog-api", dependency_graph=graph)
        assert "catalog-api" in result["rca_note"]

    def test_rca_note_mentions_affected_services(self):
        graph = _dep_graph(("svc-a", "svc-b"))
        result = detect("svc-a", dependency_graph=graph)
        assert "svc-b" in result["rca_note"] or "svc-a" in result["rca_note"]

    def test_rca_note_empty_when_no_affected(self):
        result = detect("")
        # Empty root service — note may be empty
        assert isinstance(result["rca_note"], str)


# ── blast_radius_detector_node ────────────────────────────────────────────────

class TestBlastRadiusDetectorNode:
    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.blast_radius_detector_node import blast_radius_detector_node
        result = blast_radius_detector_node({})
        assert "blast_radius_result" in result

    def test_writes_blast_radius_result(self):
        from src.graph.nodes.blast_radius_detector_node import blast_radius_detector_node
        state = {
            "t0_candidate": {"t0_service": "catalog-api"},
            "ranked_evidence": [_ev("catalog-api")],
        }
        result = blast_radius_detector_node(state)
        br = result["blast_radius_result"]
        for f in ("root_service", "affected_services", "severity", "confidence"):
            assert f in br

    def test_extracts_trace_failures_from_trace_comparison(self):
        from src.graph.nodes.blast_radius_detector_node import blast_radius_detector_node
        state = {
            "t0_candidate": {"t0_service": "svc-a"},
            "trace_comparison": {
                "failed_service": "catalog-api",
                "latency_regressions": [{"service": "postgres", "ratio": 5.0}],
                "missing_services": ["auth-service"],
            },
        }
        result = blast_radius_detector_node(state)
        affected = result["blast_radius_result"]["affected_services"]
        assert "catalog-api" in affected

    def test_uses_correlation_related_incidents(self):
        from src.graph.nodes.blast_radius_detector_node import blast_radius_detector_node
        state = {
            "t0_candidate": {"t0_service": "svc-a"},
            "correlation_result": {
                "related_incidents": [_related("svc-b", "svc-a")],
            },
        }
        result = blast_radius_detector_node(state)
        affected = result["blast_radius_result"]["affected_services"]
        assert "svc-b" in affected


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_blast_radius_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "blast_radius_result" in IncidentState.__annotations__
