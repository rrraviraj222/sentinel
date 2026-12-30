"""
Graph Builders - Mermaid graph generation for RCA visualizations.
"""

from src.ui.state_adapter import (
    get_dependency_graph,
    get_dependency_chain,
    get_impacts,
    get_root_service,
    get_blast_radius,
)


def build_dependency_mermaid(state: dict) -> str | None:
    """Build mermaid dependency graph from state data."""
    dep_graph = get_dependency_graph(state)
    dependency_chain = get_dependency_chain(state)
    trace_edges = state.get("runtime_trace_edges") or []
    failure_prop = state.get("failure_propagation") or []
    root_cause_svc = get_root_service(state)
    degraded = _get_degraded_services(state)

    nodes = set()
    edges = []

    # From runtime_graph (new format: {service: [downstream_services]})
    for svc, downstreams in dep_graph.items():
        nodes.add(svc)
        if isinstance(downstreams, list):
            for dep in downstreams:
                nodes.add(dep)
                edges.append((svc, dep, ""))
        elif isinstance(downstreams, dict):
            for dep, meta in downstreams.items():
                nodes.add(dep)
                label = ""
                if isinstance(meta, dict):
                    if meta.get("latency"):
                        label = f"|{meta['latency']}ms|"
                    elif meta.get("error_rate"):
                        label = f"|err:{meta['error_rate']}%|"
                edges.append((svc, dep, label))

    # From dependency_chain (ordered list)
    if not edges and dependency_chain:
        for i in range(len(dependency_chain) - 1):
            src = dependency_chain[i]
            dst = dependency_chain[i + 1]
            nodes.add(src)
            nodes.add(dst)
            edges.append((src, dst, ""))

    # From trace edges
    for edge in trace_edges[:20]:
        if isinstance(edge, dict):
            src = edge.get("source") or edge.get("caller", "")
            dst = edge.get("target") or edge.get("callee", "")
            if src and dst:
                nodes.add(src)
                nodes.add(dst)
                label = ""
                if edge.get("latency_ms"):
                    label = f"|{edge['latency_ms']}ms|"
                elif edge.get("error"):
                    label = "|ERROR|"
                edges.append((src, dst, label))

    # From failure propagation
    for prop in failure_prop[:15]:
        if isinstance(prop, dict):
            src = prop.get("from_service") or prop.get("source", "")
            dst = prop.get("to_service") or prop.get("target", "")
            if src and dst:
                nodes.add(src)
                nodes.add(dst)
                edges.append((src, dst, "|propagation|"))

    if not edges:
        return None

    # Deduplicate edges
    seen = set()
    unique_edges = []
    for s, d, l in edges:
        key = (s, d)
        if key not in seen:
            seen.add(key)
            unique_edges.append((s, d, l))

    # Build mermaid
    lines = ["graph TD"]
    node_ids = {}
    for i, node in enumerate(sorted(nodes)):
        nid = f"N{i}"
        node_ids[node] = nid
        lines.append(f"    {nid}[{node}]")

    for src, dst, label in unique_edges:
        sid = node_ids.get(src, src)
        did = node_ids.get(dst, dst)
        if label:
            lines.append(f"    {sid} -->{label} {did}")
        else:
            lines.append(f"    {sid} --> {did}")

    # Styles
    if root_cause_svc and root_cause_svc in node_ids:
        lines.append(f"    style {node_ids[root_cause_svc]} fill:#ff4d4f,color:#fff")
    for svc in degraded:
        if svc in node_ids and svc != root_cause_svc:
            lines.append(f"    style {node_ids[svc]} fill:#faad14,color:#fff")
    for node in nodes:
        if node not in degraded and node != root_cause_svc and node in node_ids:
            lines.append(f"    style {node_ids[node]} fill:#52c41a,color:#fff")

    return "\n".join(lines)


def build_blast_radius_mermaid(state: dict) -> str | None:
    """Build blast radius propagation graph."""
    blast = get_blast_radius(state)
    root_svc = get_root_service(state) or blast.get("root_service", "")
    cascading = state.get("cascading_failure_paths") or []
    impacts = get_impacts(state)
    direct = impacts["direct"]
    indirect = impacts["indirect"]
    all_impacted = impacts["all_impacted"]

    if not all_impacted and not cascading:
        return None

    lines = ["graph TD"]
    root_id = "ROOT"
    lines.append(f"    {root_id}[{root_svc or 'Root Cause'}]")
    lines.append(f"    style {root_id} fill:#ff4d4f,color:#fff")

    # Direct impacts
    for i, svc in enumerate(direct[:6] or all_impacted[:6]):
        name = svc.get("name", svc.get("service", str(svc))) if isinstance(svc, dict) else str(svc)
        nid = f"D{i}"
        lines.append(f"    {root_id} -->|direct| {nid}[{name}]")
        lines.append(f"    style {nid} fill:#ff7a45,color:#fff")

    # Indirect impacts
    for i, svc in enumerate(indirect[:6]):
        name = svc.get("name", svc.get("service", str(svc))) if isinstance(svc, dict) else str(svc)
        nid = f"I{i}"
        prev_id = f"D{min(i, len(direct)-1)}" if direct else root_id
        lines.append(f"    {prev_id} -->|indirect| {nid}[{name}]")
        lines.append(f"    style {nid} fill:#faad14,color:#fff")

    # Cascading paths
    for i, path in enumerate(cascading[:8]):
        if isinstance(path, dict):
            chain = path.get("path") or path.get("services") or []
            for j in range(len(chain) - 1):
                src_name = chain[j] if isinstance(chain[j], str) else chain[j].get("service", str(chain[j]))
                dst_name = chain[j+1] if isinstance(chain[j+1], str) else chain[j+1].get("service", str(chain[j+1]))
                sid = f"C{i}_{j}"
                did = f"C{i}_{j+1}"
                lines.append(f"    {sid}[{src_name}] -->|cascade| {did}[{dst_name}]")
                lines.append(f"    style {sid} fill:#faad14,color:#fff")
                lines.append(f"    style {did} fill:#faad14,color:#fff")

    # Customer impact node
    customer_impact = blast.get("customer_impact") if isinstance(blast, dict) else None
    if customer_impact or all_impacted:
        lines.append(f"    IMPACT[Customer Impact]")
        lines.append(f"    style IMPACT fill:#722ed1,color:#fff")
        if all_impacted:
            last_direct = f"D{min(len(direct or all_impacted)-1, 5)}"
            lines.append(f"    {last_direct} --> IMPACT")

    return "\n".join(lines)


def _get_root_cause_service(state: dict) -> str:
    """Extract root cause service name from state."""
    return get_root_service(state)


def _get_degraded_services(state: dict) -> set:
    """Get set of degraded/failing services."""
    degraded = set()
    failure_prop = state.get("failure_propagation") or []
    for prop in failure_prop:
        if isinstance(prop, dict):
            for key in ("from_service", "to_service", "source", "target"):
                if prop.get(key):
                    degraded.add(prop[key])

    blast = state.get("blast_radius") or {}
    if isinstance(blast, dict):
        for svc in blast.get("affected_services") or blast.get("services") or []:
            name = svc.get("name", svc.get("service", str(svc))) if isinstance(svc, dict) else str(svc)
            degraded.add(name)

    return degraded
