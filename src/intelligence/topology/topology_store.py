"""
Topology Store
===============
JSONL-backed persistence for topology edges.

Storage: cache/topology/edges.jsonl
One JSON object per line.

Each edge represents a directed dependency:
    service A calls service B

Edge schema:
{
    "from_service":  str,
    "to_service":    str,
    "confidence":    float,   # 0.0 – 1.0
    "sources":       list[str],  # ["trace", "k8s", "config", "doc", "golden_trace"]
    "last_seen":     str,     # ISO timestamp of most recent observation
    "first_seen":    str,     # ISO timestamp of first observation
    "observation_count": int, # how many times this edge was observed
    "stale":         bool,    # True if not seen in STALE_DAYS
}

Merge rules:
  - Same (from, to) pair → merge: union sources, max confidence, update last_seen
  - observation_count incremented on each merge
  - stale=True if last_seen > STALE_DAYS ago

Public API:
    save_edges(edges)                    -> None
    load_all(store_path)                 -> list[dict]
    load_for_service(service, store_path) -> list[dict]
    merge_edges(existing, new_edges)     -> list[dict]
    mark_stale(edges, stale_days)        -> list[dict]
"""
from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

_STORE_PATH = Path("cache/topology/edges.jsonl")
_STALE_DAYS = 7   # edges not seen in 7 days are marked stale


# ── Public API ────────────────────────────────────────────────────────────────

def save_edges(edges: list[dict], store_path: Path | None = None) -> None:
    """Persist edges to the store (overwrites existing file)."""
    path = store_path or _STORE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for edge in edges:
            f.write(json.dumps(_normalise(edge)) + "\n")


def load_all(store_path: Path | None = None) -> list[dict]:
    """Load all edges from the store. Returns [] if missing or corrupt."""
    path = store_path or _STORE_PATH
    if not path.exists():
        return []
    edges: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                edges.append(json.loads(line))
            except Exception:
                continue
    except Exception:
        return []
    return edges


def load_for_service(
    service: str,
    store_path: Path | None = None,
    include_stale: bool = False,
) -> list[dict]:
    """
    Return edges where service is the caller (from_service) or callee (to_service).
    Excludes stale edges by default.
    """
    all_edges = load_all(store_path)
    svc = service.lower()
    return [
        e for e in all_edges
        if (e.get("from_service", "").lower() == svc
            or e.get("to_service", "").lower() == svc)
        and (include_stale or not e.get("stale", False))
    ]


def merge_edges(existing: list[dict], new_edges: list[dict]) -> list[dict]:
    """
    Merge new_edges into existing, deduplicating by (from_service, to_service).

    Merge rules:
      - Same pair → union sources, max confidence, update last_seen, increment count
      - New pair → add as-is
    """
    index: dict[tuple[str, str], dict] = {}
    for edge in existing:
        key = (_key(edge.get("from_service", "")), _key(edge.get("to_service", "")))
        index[key] = dict(edge)

    for edge in new_edges:
        key = (_key(edge.get("from_service", "")), _key(edge.get("to_service", "")))
        if key in index:
            existing_edge = index[key]
            # Union sources
            old_sources = set(existing_edge.get("sources") or [])
            new_sources = set(edge.get("sources") or [])
            existing_edge["sources"] = sorted(old_sources | new_sources)
            # Max confidence
            existing_edge["confidence"] = max(
                float(existing_edge.get("confidence") or 0.0),
                float(edge.get("confidence") or 0.0),
            )
            # Update last_seen to most recent
            old_ts = existing_edge.get("last_seen") or ""
            new_ts = edge.get("last_seen") or ""
            existing_edge["last_seen"] = max(old_ts, new_ts) if old_ts and new_ts else (new_ts or old_ts)
            # Increment observation count
            existing_edge["observation_count"] = (
                int(existing_edge.get("observation_count") or 1) + 1
            )
            existing_edge["stale"] = False
        else:
            index[key] = _normalise(edge)

    return list(index.values())


def mark_stale(edges: list[dict], stale_days: int = _STALE_DAYS) -> list[dict]:
    """Mark edges as stale if last_seen is older than stale_days."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=stale_days)
    result = []
    for edge in edges:
        e = dict(edge)
        last_seen = e.get("last_seen") or ""
        if last_seen:
            try:
                ts = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
                e["stale"] = ts < cutoff
            except Exception:
                pass
        result.append(e)
    return result


def to_dependency_map(edges: list[dict]) -> dict:
    """
    Convert topology edges to the standard dependency_map format
    used by blast_radius, pivot, and dependency_graph.

    Returns {"edges": [{"from": str, "to": str, "weight": float, "stale": bool}]}
    """
    return {
        "edges": [
            {
                "from":   e.get("from_service") or "",
                "to":     e.get("to_service") or "",
                "weight": float(e.get("confidence") or 0.5),
                "stale":  bool(e.get("stale", False)),
            }
            for e in edges
        ]
    }


# ── Helpers ───────────────────────────────────────────────────────────────────

def _normalise(edge: dict) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "from_service":      (edge.get("from_service") or edge.get("from") or "").strip().lower(),
        "to_service":        (edge.get("to_service") or edge.get("to") or "").strip().lower(),
        "confidence":        round(float(edge.get("confidence") or 0.5), 4),
        "sources":           sorted(set(edge.get("sources") or [])),
        "last_seen":         edge.get("last_seen") or now,
        "first_seen":        edge.get("first_seen") or now,
        "observation_count": int(edge.get("observation_count") or 1),
        "stale":             bool(edge.get("stale", False)),
    }


def _key(service: str) -> str:
    return service.strip().lower()
