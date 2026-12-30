"""
Incident Memory
================
Loads and queries past incidents for a service.

Used by:
  - planner.plan()  → "catalog-api has recent OOM history — check K8s first"
  - pivot.pivot()   → "this service has cascaded before via this path"
  - RCA generator   → "similar incident found 3 days ago"

Source: artifacts/incident_memory/history.jsonl
Each line is a JSON object:
{
    "incident_id":        str,
    "timestamp":          str,   # ISO
    "service":            str,
    "root_service":       str,
    "root_signal":        str,   # oom | deployment | latency | error_log | ...
    "root_cause_pattern": str,   # oom_memory_leak | deployment_rollback | ...
    "summary":            str,
    "resolution":         str,
    "duration_minutes":   int,
    "severity":           str,   # P1 | P2 | P3
}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path


# ── Schema ────────────────────────────────────────────────────────────────────

@dataclass
class IncidentSummary:
    incident_id:        str
    timestamp:          str              = ""
    service:            str              = ""
    root_service:       str              = ""
    root_signal:        str              = ""
    root_cause_pattern: str              = ""
    summary:            str              = ""
    resolution:         str              = ""
    duration_minutes:   int              = 0
    severity:           str              = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "IncidentSummary":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


# ── Public API ────────────────────────────────────────────────────────────────

def get_recent_incidents(
    service_name: str,
    limit: int = 5,
    history: list[dict] | None = None,
) -> list[IncidentSummary]:
    """
    Return the most recent incidents involving service_name.

    Args:
        service_name: canonical service name
        limit:        max incidents to return
        history:      pre-loaded history (for testing / injection)
    """
    raw = history if history is not None else _load_history()
    relevant = [
        inc for inc in raw
        if _involves(inc, service_name)
    ]
    relevant.sort(key=lambda x: x.get("timestamp") or "", reverse=True)
    return [IncidentSummary.from_dict(inc) for inc in relevant[:limit]]


def get_common_patterns(
    service_name: str,
    history: list[dict] | None = None,
) -> list[str]:
    """
    Return the most common root_cause_pattern values for a service.
    Ordered by frequency desc.
    """
    from collections import Counter
    incidents = get_recent_incidents(service_name, limit=20, history=history)
    patterns = [inc.root_cause_pattern for inc in incidents if inc.root_cause_pattern]
    counts = Counter(patterns)
    return [p for p, _ in counts.most_common()]


def get_upstream_oom_risk(
    upstreams: list[str],
    history: list[dict] | None = None,
) -> list[str]:
    """
    Return upstream services that have OOM in their recent incident history.
    Used by planner to prioritize K8s checks on those services.
    """
    raw = history if history is not None else _load_history()
    at_risk: list[str] = []
    for svc in upstreams:
        relevant = [
            inc for inc in raw
            if _involves(inc, svc)
            and ("oom" in (inc.get("root_signal") or "").lower()
                 or "oom" in (inc.get("root_cause_pattern") or "").lower())
        ]
        if relevant:
            at_risk.append(svc)
    return at_risk


def append_incident(incident: IncidentSummary) -> None:
    """Append a new incident to the history file."""
    path = _history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(incident.to_dict()) + "\n")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _involves(incident: dict, service_name: str) -> bool:
    svc = (incident.get("service") or incident.get("root_service") or "").lower()
    name = service_name.lower()
    return name in svc or svc in name


def _load_history() -> list[dict]:
    path = _history_path()
    if not path.exists():
        return []
    try:
        lines = path.read_text().strip().splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    except Exception:
        return []


def _history_path() -> Path:
    return Path("artifacts/incident_memory/history.jsonl")
