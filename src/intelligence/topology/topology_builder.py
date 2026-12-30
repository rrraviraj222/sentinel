"""
Topology Builder
=================
Builds a living service topology by merging dependency edges from
multiple sources with confidence scoring.

Sources (in confidence order):
  1. trace          — GCP/Jaeger traces (strongest: actual runtime traffic)
  2. k8s            — K8s service labels, selectors, env vars
  3. config         — Helm values, app configs, service env vars
  4. golden_trace   — Successful golden trace sequences
  5. registry       — Service registry / static dependency map
  6. doc            — Confluence/architecture docs (weakest)

Confidence weights per source:
    trace        → 0.90
    k8s          → 0.75
    config       → 0.65
    golden_trace → 0.80
    registry     → 0.60
    doc          → 0.40

Multi-source boost:
    2 sources agree → +0.05
    3+ sources agree → +0.10

Staleness decay:
    last_seen > 7 days → confidence × 0.7
    last_seen > 14 days → confidence × 0.5
    last_seen > 30 days → stale=True

Output per service:
{
    "service":     str,
    "upstreams":   list[str],   # services this service calls
    "downstreams": list[str],   # services that call this service
    "edges":       list[dict],  # full edge records
    "confidence":  float,       # average confidence of edges
    "last_seen":   str,         # most recent edge observation
    "sources":     list[str],   # all sources contributing to this topology
}
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta

from src.intelligence.topology.topology_store import (
    merge_edges, mark_stale, to_dependency_map, _normalise,
)

# ── Source confidence weights ─────────────────────────────────────────────────

_SOURCE_CONFIDENCE: dict[str, float] = {
    "trace":        0.90,
    "golden_trace": 0.80,
    "k8s":          0.75,
    "config":       0.65,
    "registry":     0.60,
    "doc":          0.40,
}

_MULTI_SOURCE_BOOST = {2: 0.05, 3: 0.10}

# Staleness decay factors
_DECAY_7D  = 0.70
_DECAY_14D = 0.50
_STALE_30D = 30


# ── Public API ────────────────────────────────────────────────────────────────

def build_topology(
    service: str,
    trace_edges: list[dict] | None = None,
    k8s_edges: list[dict] | None = None,
    config_edges: list[dict] | None = None,
    golden_trace_edges: list[dict] | None = None,
    registry_edges: list[dict] | None = None,
    doc_edges: list[dict] | None = None,
    existing_edges: list[dict] | None = None,
) -> dict:
    """
    Build topology for a service by merging edges from all available sources.

    Each source list contains raw edge dicts:
        {"from_service": str, "to_service": str}
    The builder assigns confidence based on source type.

    Returns a TopologyResult dict.
    """
    all_new: list[dict] = []

    source_map = {
        "trace":        trace_edges or [],
        "golden_trace": golden_trace_edges or [],
        "k8s":          k8s_edges or [],
        "config":       config_edges or [],
        "registry":     registry_edges or [],
        "doc":          doc_edges or [],
    }

    now = datetime.now(timezone.utc).isoformat()

    for source_name, edges in source_map.items():
        base_conf = _SOURCE_CONFIDENCE.get(source_name, 0.50)
        for raw in edges:
            frm = (raw.get("from_service") or raw.get("from") or "").strip().lower()
            to  = (raw.get("to_service")   or raw.get("to")   or "").strip().lower()
            if not frm or not to or frm == to:
                continue
            all_new.append({
                "from_service":      frm,
                "to_service":        to,
                "confidence":        base_conf,
                "sources":           [source_name],
                "last_seen":         raw.get("last_seen") or now,
                "first_seen":        raw.get("first_seen") or now,
                "observation_count": 1,
                "stale":             False,
            })

    # Merge with existing edges
    merged = merge_edges(existing_edges or [], all_new)

    # Apply multi-source confidence boost
    merged = [_apply_multi_source_boost(e) for e in merged]

    # Apply staleness decay
    merged = _apply_staleness_decay(merged)

    # Mark stale
    merged = mark_stale(merged)

    # Build topology result for the specific service
    return _build_result(service, merged)


def build_topology_from_state(service: str, state: dict) -> dict:
    """
    Build topology for a service using data already in the graph state.

    Extracts edges from:
      - state["runtime_trace_edges"]   → trace source
      - state["trace_data"]            → trace source
      - state["runtime_dependency_graph"] → registry source
    """
    trace_edges: list[dict] = []

    # From runtime_trace_edges
    for edge in (state.get("runtime_trace_edges") or []):
        frm = edge.get("from") or edge.get("caller") or ""
        to  = edge.get("to")   or edge.get("callee") or ""
        if frm and to:
            trace_edges.append({"from_service": frm, "to_service": to})

    # From trace_data spans
    for span in (state.get("trace_data") or []):
        svc = span.get("service") or ""
        parent_id = span.get("parent_span_id") or ""
        if svc and parent_id:
            # We can't resolve parent service here without span_map,
            # but we can record the service as a node
            pass

    # From runtime_dependency_graph
    registry_edges: list[dict] = []
    runtime_graph = state.get("runtime_dependency_graph") or {}
    if isinstance(runtime_graph, dict):
        for frm, targets in runtime_graph.items():
            for to in (targets or []):
                registry_edges.append({"from_service": frm, "to_service": to})

    # Load existing from store
    try:
        from src.intelligence.topology.topology_store import load_for_service
        existing = load_for_service(service)
    except Exception:
        existing = []

    return build_topology(
        service=service,
        trace_edges=trace_edges,
        registry_edges=registry_edges,
        existing_edges=existing,
    )


def get_topology(service: str, store_path=None) -> dict:
    """
    Load topology for a service from the store.
    Returns a TopologyResult dict (empty if not found).
    """
    try:
        from src.intelligence.topology.topology_store import load_for_service
        edges = load_for_service(service, store_path=store_path)
    except Exception:
        edges = []
    return _build_result(service, edges)


# ── Confidence adjustments ────────────────────────────────────────────────────

def _apply_multi_source_boost(edge: dict) -> dict:
    """Boost confidence when multiple sources agree on the same edge."""
    n_sources = len(set(edge.get("sources") or []))
    boost = _MULTI_SOURCE_BOOST.get(min(n_sources, 3), 0.0)
    if boost > 0:
        edge = dict(edge)
        edge["confidence"] = round(min(1.0, float(edge.get("confidence") or 0.5) + boost), 4)
    return edge


def _apply_staleness_decay(edges: list[dict]) -> list[dict]:
    """Reduce confidence for edges not seen recently."""
    now = datetime.now(timezone.utc)
    result = []
    for edge in edges:
        e = dict(edge)
        last_seen = e.get("last_seen") or ""
        if last_seen:
            try:
                ts = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
                age_days = (now - ts).total_seconds() / 86400
                conf = float(e.get("confidence") or 0.5)
                if age_days > _STALE_30D:
                    e["stale"] = True
                elif age_days > 14:
                    e["confidence"] = round(conf * _DECAY_14D, 4)
                elif age_days > 7:
                    e["confidence"] = round(conf * _DECAY_7D, 4)
            except Exception:
                pass
        result.append(e)
    return result


# ── Result builder ────────────────────────────────────────────────────────────

def _build_result(service: str, edges: list[dict]) -> dict:
    """Build a TopologyResult dict for a service from its edges."""
    svc_lower = service.lower()

    upstreams:   list[str] = []
    downstreams: list[str] = []
    all_sources: set[str]  = set()
    confidences: list[float] = []
    last_seen_ts: str = ""

    for edge in edges:
        if edge.get("stale"):
            continue
        frm = edge.get("from_service") or ""
        to  = edge.get("to_service") or ""
        conf = float(edge.get("confidence") or 0.5)
        ls   = edge.get("last_seen") or ""

        if frm == svc_lower and to:
            upstreams.append(to)
        if to == svc_lower and frm:
            downstreams.append(frm)

        all_sources.update(edge.get("sources") or [])
        confidences.append(conf)
        if ls > last_seen_ts:
            last_seen_ts = ls

    avg_conf = round(sum(confidences) / len(confidences), 4) if confidences else 0.0

    return {
        "service":     service,
        "upstreams":   list(dict.fromkeys(upstreams)),
        "downstreams": list(dict.fromkeys(downstreams)),
        "edges":       [e for e in edges if not e.get("stale")],
        "confidence":  avg_conf,
        "last_seen":   last_seen_ts,
        "sources":     sorted(all_sources),
    }
