"""
Topology Refresh Node
======================
Runs after: service_profile
Runs before: similar_incidents

Refreshes the service topology for the current incident's service
by merging edges from all available state sources.

Writes:
  - topology_result   dict   — TopologyResult for the reported service
  - dependency_map    dict   — standard {"edges": [...]} format for downstream nodes

Downstream nodes that read dependency_map:
  - blast_radius_detector_node
  - dependency_pivot_node
  - blast_radius_node (legacy)
  - build_dependency_context()

State reads:
    canonical_service_name / parsed_input.service_name
    runtime_trace_edges
    runtime_dependency_graph
    trace_data

State writes:
    topology_result   dict
    dependency_map    dict   (merged: existing + freshly built)
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.topology.topology_builder import build_topology_from_state, get_topology
from src.intelligence.topology.topology_store import save_edges, load_all, merge_edges, to_dependency_map

logger = get_logger()

_EMPTY_RESULT = {
    "service":     "",
    "upstreams":   [],
    "downstreams": [],
    "edges":       [],
    "confidence":  0.0,
    "last_seen":   "",
    "sources":     [],
}


@safe_node("topology_refresh", fallback={
    "topology_result": _EMPTY_RESULT,
})
def topology_refresh_node(state: IncidentState) -> dict:
    parsed  = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or parsed.get("service_name")
        or ""
    )

    if not service:
        logger.info("[topology_refresh] no service — skipping")
        return {"topology_result": _EMPTY_RESULT}

    # Build topology from state sources
    result = build_topology_from_state(service, dict(state))

    # Persist new edges to store (non-blocking — failures are silent)
    _persist_edges(result.get("edges") or [])

    # Build updated dependency_map for downstream nodes
    # Merge: existing store edges + freshly built edges
    try:
        all_stored = load_all()
        dep_map = to_dependency_map(all_stored)
    except Exception:
        dep_map = to_dependency_map(result.get("edges") or [])

    logger.info(
        f"[topology_refresh] service={service} "
        f"upstreams={result.get('upstreams')} "
        f"downstreams={result.get('downstreams')} "
        f"confidence={result.get('confidence'):.2f} "
        f"sources={result.get('sources')}"
    )

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_topology
        trace_state = dict(state)
        trace_state["runtime_dependency_graph"] = dep_map
        trace_state["canonical_service_name"] = service
        trace_topology(trace_state)
    except Exception:
        pass

    return {
        "topology_result": result,
        "dependency_map":  dep_map,
    }


def _persist_edges(edges: list[dict]) -> None:
    """Persist topology edges to store. Silent on failure."""
    try:
        if not edges:
            return
        existing = load_all()
        merged = merge_edges(existing, edges)
        save_edges(merged)
    except Exception:
        pass
