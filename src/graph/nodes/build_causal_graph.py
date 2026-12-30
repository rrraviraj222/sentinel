from src.state.incident_state import IncidentState
from src.common.logger import get_logger

logger = get_logger()

MAX_CAUSAL_DEPTH = 5


def _add_edge(created: list, seen_edges: set, src: str, dst: str, **kwargs) -> None:
    """Add edge rejecting self-edges and duplicates."""
    if src == dst:
        logger.info(f"[causal_chain] skipped self edge service={src}")
        return
    key = (src, dst)
    if key in seen_edges:
        return
    seen_edges.add(key)
    edge = {"source": src, "target": dst, **kwargs}
    created.append(edge)
    logger.info(f"[causal_chain] added edge source={src} target={dst}")


def _dedup_chain(chain: list[str]) -> list[str]:
    seen: set = set()
    result = []
    for svc in chain:
        if svc and svc not in seen:
            result.append(svc)
            seen.add(svc)
    return result


def _traverse_chain(start: str, edges: list[dict]) -> list[str]:
    """BFS traversal with visited set and max depth — no loops."""
    adjacency: dict[str, list[str]] = {}
    for e in edges:
        src, dst = e.get("source", ""), e.get("target", "")
        if src and dst and src != dst:
            adjacency.setdefault(src, []).append(dst)

    chain = [start]
    visited: set = {start}
    queue = [(start, 0)]

    while queue:
        current, depth = queue.pop(0)
        if depth >= MAX_CAUSAL_DEPTH:
            continue
        for neighbor in adjacency.get(current, []):
            if neighbor not in visited:
                visited.add(neighbor)
                chain.append(neighbor)
                queue.append((neighbor, depth + 1))

    return chain


def build_causal_graph_node(state: IncidentState) -> dict:

    parsed = state.get("parsed_input", {}) or {}
    service = (
        parsed.get("service_name")
        or state.get("service_name")
        or "unknown"
    )

    created: list = []
    seen_edges: set = set()

    # Prefer real dependency graph
    try:
        from src.integrations.knowledge_graph.dependency_core import get_downstream_services

        if service and service != "unknown":
            dep_result = get_downstream_services(service, max_depth=3)

            for edge in dep_result.get("edges", []) or []:
                src = edge.get("source") or service
                dst = edge.get("target")

                if not src or not dst:
                    continue
                if src == "unknown" and dst == "unknown":
                    continue

                _add_edge(
                    created, seen_edges, src, dst,
                    relation="depends_on",
                    direction="upstream_to_downstream",
                    endpoint=edge.get("endpoint", ""),
                    protocol=edge.get("protocol", edge.get("call_type", "unknown")),
                    confidence=edge.get("confidence", 0.0),
                    confidence_label=edge.get("confidence_label", "unknown"),
                    depth=edge.get("depth", 1),
                    reason=edge.get("reason", ""),
                )

    except Exception as e:
        logger.warning(f"[causal_chain] dependency lookup failed: {e}")

    # Fallback: build from causal_evidence — only when services differ
    if not created:
        evidence = state.get("causal_evidence", []) or []

        for i in range(len(evidence) - 1):
            current = evidence[i] or {}
            nxt = evidence[i + 1] or {}

            current_service = str(current.get("service") or current.get("service_name") or "")
            next_service = str(nxt.get("service") or nxt.get("service_name") or "")

            # Skip if either is unknown or they are the same service
            if not current_service or not next_service:
                continue
            if current_service == next_service:
                logger.info(f"[causal_chain] skipped self edge service={current_service}")
                continue

            current_signal = str(current.get("signal") or current.get("reason") or "signal")
            next_signal = str(nxt.get("signal") or nxt.get("reason") or "signal")

            _add_edge(
                created, seen_edges,
                f"{current_service}:{current_signal}",
                f"{next_service}:{next_signal}",
                relation="causes",
                direction="upstream_to_downstream",
                protocol="unknown",
                confidence=0.0,
                confidence_label="fallback",
                depth=1,
                reason="inferred from evidence sequence",
            )

    # Build deduplicated dependency chain for state
    raw_chain = _traverse_chain(service, created)
    clean_chain = _dedup_chain(raw_chain)
    logger.info(f"[causal_chain] final_chain={clean_chain}")
    for edge in created:
        logger.info(
            f"[causal_edge] {edge.get('source')} -> {edge.get('target')} "
            f"[{edge.get('protocol', 'unknown')}] confidence={edge.get('confidence', 0.0)} "
            f"({edge.get('confidence_label', 'unknown')})"
        )

    return {
        "causal_graph_edges": created,
        "dependency_chain": clean_chain,
    }
