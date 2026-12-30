"""
Dependency Graph Context
=========================
Builds an enriched dependency view for a specific service.

Used by:
  - pivot.pivot()  → constrain traversal to known critical paths
  - planner.plan() → identify which upstream services to investigate first

Sources:
  - dependency_map edges (primary)
  - service registry critical_paths
  - GCP trace edges (runtime_trace_edges from state)
  - Confluence/architecture docs (optional, via knowledge agent)

DependencyContext:
{
    "service":          str,
    "upstreams":        list[str],   # direct upstream services
    "downstreams":      list[str],   # direct downstream services
    "critical_path":    list[str],   # ordered: service → ... → leaf
    "known_path_set":   set[str],    # all services on any known path
    "edge_weights":     dict[str, float],  # service → weight (0-1)
    "runtime_edges":    list[dict],  # from GCP traces (may differ from static map)
    "source":           str,         # "registry" | "dependency_map" | "runtime" | "empty"
}
"""
from __future__ import annotations

from dataclasses import dataclass, field


# ── Schema ────────────────────────────────────────────────────────────────────

@dataclass
class DependencyContext:
    service:        str
    upstreams:      list[str]        = field(default_factory=list)
    downstreams:    list[str]        = field(default_factory=list)
    critical_path:  list[str]        = field(default_factory=list)
    known_path_set: set[str]         = field(default_factory=set)
    edge_weights:   dict[str, float] = field(default_factory=dict)
    runtime_edges:  list[dict]       = field(default_factory=list)
    source:         str              = "empty"

    def is_on_known_path(self, candidate: str) -> bool:
        """Return True if candidate is on any known dependency path."""
        return candidate in self.known_path_set or candidate in self.upstreams

    def weight_for(self, upstream: str) -> float:
        """Return edge weight for an upstream service (default 0.5)."""
        return self.edge_weights.get(upstream, 0.5)


# ── Public API ────────────────────────────────────────────────────────────────

def build_dependency_context(
    service_name: str,
    dependency_map: dict | None = None,
    runtime_trace_edges: list[dict] | None = None,
    service_profile: "ServiceProfile | None" = None,  # type: ignore[name-defined]
) -> DependencyContext:
    """
    Build a DependencyContext for a service from available sources.

    Priority:
      1. Runtime trace edges (most accurate — actual traffic)
      2. Dependency map (static, from cache)
      3. Service profile critical_paths (from registry)
    """
    ctx = DependencyContext(service=service_name)

    dep_map = dependency_map or _load_dependency_map()
    edges = dep_map.get("edges") or []

    # ── Static dependency map ─────────────────────────────────────────────────
    for edge in edges:
        if edge.get("stale"):
            continue
        frm = edge.get("from") or ""
        to = edge.get("to") or ""
        weight = float(edge.get("weight", 0.5))

        if frm == service_name and to:
            ctx.upstreams.append(to)
            ctx.edge_weights[to] = weight
            ctx.known_path_set.add(to)

        if to == service_name and frm:
            ctx.downstreams.append(frm)
            ctx.known_path_set.add(frm)

    ctx.upstreams = list(dict.fromkeys(ctx.upstreams))
    ctx.downstreams = list(dict.fromkeys(ctx.downstreams))

    if ctx.upstreams or ctx.downstreams:
        ctx.source = "dependency_map"

    # ── Runtime trace edges (override/augment) ────────────────────────────────
    if runtime_trace_edges:
        for edge in runtime_trace_edges:
            frm = edge.get("from") or edge.get("caller") or ""
            to = edge.get("to") or edge.get("callee") or ""
            if frm == service_name and to and to not in ctx.upstreams:
                ctx.upstreams.append(to)
                ctx.known_path_set.add(to)
                ctx.edge_weights[to] = float(edge.get("error_rate", 0.5))
        ctx.runtime_edges = runtime_trace_edges
        ctx.source = "runtime"

    # ── Service profile critical paths ────────────────────────────────────────
    if service_profile is not None:
        for svc in (service_profile.critical_paths or []):
            ctx.known_path_set.add(svc)
        if service_profile.critical_paths:
            ctx.critical_path = service_profile.critical_paths
            if ctx.source == "empty":
                ctx.source = "registry"

    # Build critical path from upstreams if not set
    if not ctx.critical_path and ctx.upstreams:
        ctx.critical_path = [service_name] + ctx.upstreams[:4]

    return ctx


# ── Disk I/O ──────────────────────────────────────────────────────────────────

def _load_dependency_map() -> dict:
    try:
        from pathlib import Path
        import json
        # Read from service registry (single source of truth)
        reg_path = Path("data/service_registry.json")
        if reg_path.exists():
            registry = json.loads(reg_path.read_text(encoding="utf-8"))
            edges = []
            for ns_name, ns_data in registry.items():
                if not isinstance(ns_data, dict) or "services" not in ns_data:
                    continue
                for svc_name, svc_data in ns_data.get("services", {}).items():
                    deps = svc_data.get("dependencies", {})
                    for dep in deps.get("upstream", []):
                        edges.append({
                            "from": svc_name,
                            "to": dep.get("service", ""),
                            "call_type": dep.get("call_type", "unknown"),
                            "confidence": dep.get("confidence", 0.5),
                        })
            if edges:
                return {"edges": edges}
        return {"edges": []}
    except Exception:
        return {"edges": []}
