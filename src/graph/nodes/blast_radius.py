from src.state.incident_state import IncidentState
from src.common.logger import get_logger

logger = get_logger()

MAX_DEPTH = 2
MIN_CONFIDENCE = 0.7


def blast_radius_node(state: IncidentState) -> dict:

    parsed = state.get("parsed_input", {}) or {}
    service = (
        state.get("active_service")
        or parsed.get("service_name", "unknown")
    )

    # P1.3: Build runtime graph from strongest available source
    runtime_graph, dependency_chain, dep_source = _build_runtime_graph(state, service)

    logger.info(
        f"[dependency] source={dep_source} "
        f"nodes={len(runtime_graph)} "
        f"edges={sum(len(v) for v in runtime_graph.values())}"
    )

    # P1.4: Build blast radius from runtime graph only
    blast = _build_blast_radius(service, runtime_graph, dep_source)

    logger.info(
        f"[blast_radius] impacted={len(blast['impacted_services'])} "
        f"confidence={blast['confidence']}"
    )

    return {
        "blast_radius": blast,
        "runtime_graph": runtime_graph,
        "dependency_chain": dependency_chain,
    }


def _build_runtime_graph(state: dict, service: str) -> tuple[dict, list, str]:
    """
    Build runtime graph from strongest available source.
    Priority: trace_data > registry/knowledge > logs > none
    """

    # Priority 1: trace_data parent/child spans
    trace_data = state.get("trace_data") or []
    if trace_data:
        graph, chain = _graph_from_traces(trace_data)
        if graph:
            return graph, chain, "trace"

    # Priority 2: runtime_graph already in state (from gcp_node trace extraction)
    existing_graph = state.get("runtime_graph") or {}
    if isinstance(existing_graph, dict) and existing_graph:
        chain = _chain_from_graph(existing_graph, service)
        return existing_graph, chain, "trace"

    # Priority 3: registry/knowledge dependency map
    try:
        from src.integrations.knowledge_graph.dependency_core import (
            load_dependency_map,
        )
        dep_map = load_dependency_map()
        edges = [
            e for e in dep_map.get("edges", [])
            if not e.get("stale")
            and e.get("confidence", 0) >= MIN_CONFIDENCE
            and (e.get("from") == service or e.get("to") == service)
        ]
        if edges:
            graph = {}
            for edge in edges:
                src = edge["from"]
                tgt = edge["to"]
                if src not in graph:
                    graph[src] = []
                if tgt not in graph[src]:
                    graph[src].append(tgt)
            chain = _chain_from_graph(graph, service)
            return graph, chain, "registry"
    except Exception as e:
        logger.debug(f"[dependency] registry lookup failed: {e}")

    # Priority 4: nothing available
    return {}, [], "none"


def _graph_from_traces(trace_data: list) -> tuple[dict, list]:
    """Build runtime graph from trace spans using parent/child relationships."""
    graph = {}
    span_map = {}

    # Index spans by span_id
    for span in trace_data:
        if isinstance(span, dict) and span.get("span_id"):
            span_map[span["span_id"]] = span

    # Build edges from parent_span_id relationships
    ordered_services = []
    for span in trace_data:
        if not isinstance(span, dict):
            continue
        svc = span.get("service", "")
        parent_id = span.get("parent_span_id", "")

        if svc and svc not in ordered_services:
            ordered_services.append(svc)

        if parent_id and parent_id in span_map:
            parent_svc = span_map[parent_id].get("service", "")
            if parent_svc and parent_svc != svc:
                if parent_svc not in graph:
                    graph[parent_svc] = []
                if svc not in graph[parent_svc]:
                    graph[parent_svc].append(svc)

    # Fallback: ordered service chain if no parent/child found
    if not graph and len(ordered_services) > 1:
        for i in range(len(ordered_services) - 1):
            src = ordered_services[i]
            tgt = ordered_services[i + 1]
            if src not in graph:
                graph[src] = []
            if tgt not in graph[src]:
                graph[src].append(tgt)

    chain = [
        {
            "source_service": src,
            "target_service": tgt,
            "reason": "trace parent-child span",
            "confidence": 0.9,
        }
        for src, targets in graph.items()
        for tgt in targets
    ]

    return graph, chain


def _chain_from_graph(graph: dict, service: str) -> list:
    """Convert runtime_graph dict to dependency_chain list."""
    return [
        {
            "source_service": src,
            "target_service": tgt,
            "reason": "runtime graph",
            "confidence": 0.8,
        }
        for src, targets in graph.items()
        for tgt in targets
    ]


def _build_blast_radius(service: str, runtime_graph: dict, dep_source: str) -> dict:
    """Build blast radius from runtime graph with max_depth=2."""

    if not runtime_graph:
        return {
            "root_service": service,
            "direct_impacts": [],
            "indirect_impacts": [],
            "impacted_services": [],
            "confidence": "low",
            "reason": "insufficient topology data",
        }

    # Direct impacts: services that service calls
    direct = list(runtime_graph.get(service, []))

    # Indirect impacts: depth 2
    indirect = []
    for direct_svc in direct:
        for downstream in runtime_graph.get(direct_svc, []):
            if downstream != service and downstream not in direct and downstream not in indirect:
                indirect.append(downstream)

    # Upstream callers
    callers = [
        src for src, targets in runtime_graph.items()
        if service in targets and src != service
    ]

    all_impacted = list(set(direct + indirect + callers))

    confidence = (
        "high" if dep_source == "trace" and len(all_impacted) > 0
        else "medium" if dep_source == "registry" and len(all_impacted) > 0
        else "low"
    )

    return {
        "root_service": service,
        "direct_impacts": direct,
        "indirect_impacts": indirect,
        "upstream_callers": callers,
        "impacted_services": all_impacted,
        "confidence": confidence,
        "reason": f"built from {dep_source} topology (depth={MAX_DEPTH})",
    }
