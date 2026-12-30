"""
Blast Radius Detector Node
===========================
Runs after: review_board
Runs before: budget_check

Calls intelligence/blast_radius/detector.py to determine how many
services, flows, and users are affected by the current incident.

Distinct from the legacy blast_radius_node (which builds topology from
traces for the evidence_fusion path). This node runs in the intelligence
pipeline and writes blast_radius_result to state.

State reads:
    t0_candidate / dependency_pivot_result  — root service
    dependency_map / runtime_dependency_graph — topology
    correlation_result                       — related incidents
    ranked_evidence
    active_alerts
    trace_comparison                         — trace failures

State writes:
    blast_radius_result   dict   — BlastRadiusResult from detector.py
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.blast_radius.detector import detect

logger = get_logger()

_EMPTY_RESULT = {
    "root_service":      "",
    "affected_services": [],
    "affected_flows":    [],
    "severity":          "low",
    "reason":            "not computed",
    "confidence":        "low",
    "rca_note":          "",
    "downstream_depth":  0,
    "critical_services": [],
}


@safe_node("blast_radius_detector", fallback={"blast_radius_result": _EMPTY_RESULT})
def blast_radius_detector_node(state: IncidentState) -> dict:
    # Resolve root service
    pivot  = state.get("dependency_pivot_result") or {}
    t0     = state.get("t0_candidate") or {}
    parsed = state.get("parsed_input") or {}
    root_service = (
        pivot.get("root_service")
        or t0.get("t0_service")
        or state.get("canonical_service_name")
        or parsed.get("service_name")
        or ""
    )

    # Dependency graph — prefer runtime, fall back to static
    dep_graph = _load_dep_graph(state)

    # Related incidents from correlator
    correlation = state.get("correlation_result") or {}
    related_incidents = correlation.get("related_incidents") or []

    # Trace failures from trace_comparison
    trace_comp = state.get("trace_comparison") or {}
    trace_failures = _extract_trace_failures(trace_comp)

    result = detect(
        root_service=root_service,
        dependency_graph=dep_graph,
        related_incidents=related_incidents,
        ranked_evidence=state.get("ranked_evidence") or [],
        active_alerts=state.get("active_alerts") or [],
        trace_failures=trace_failures,
    )

    logger.info(
        f"[blast_radius_detector] root={root_service} "
        f"affected={len(result['affected_services'])} "
        f"severity={result['severity']} "
        f"confidence={result['confidence']}"
    )

    return {"blast_radius_result": result}


def _load_dep_graph(state: IncidentState) -> dict:
    """Load dependency graph from state or disk."""
    # Prefer runtime graph edges if available
    runtime = state.get("runtime_dependency_graph") or {}
    if runtime:
        return runtime

    # Try static dependency map from state
    dep_map = state.get("dependency_map") or {}
    if dep_map.get("edges"):
        return dep_map

    # Fall back to disk
    try:
        from src.integrations.knowledge_graph.dependency_core import load_dependency_map
        return load_dependency_map()
    except Exception:
        return {"edges": []}


def _extract_trace_failures(trace_comp: dict) -> list[dict]:
    """Extract failed hops from trace_comparison result."""
    failures: list[dict] = []

    failed_svc = trace_comp.get("failed_service") or ""
    if failed_svc:
        failures.append({"service": failed_svc, "status": "error"})

    for reg in (trace_comp.get("latency_regressions") or []):
        svc = reg.get("service") or ""
        if svc and svc != failed_svc:
            failures.append({"service": svc, "status": "latency_regression"})

    for svc in (trace_comp.get("missing_services") or []):
        if svc:
            failures.append({"service": svc, "status": "missing"})

    return failures
