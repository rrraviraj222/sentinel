"""
Incident Memory Store
======================
JSONL-backed persistence for IncidentMemory records.

Storage: artifacts/incident_memory/incidents.jsonl
One JSON object per line, newest appended last.

Public API:
    save(incident)                          -> None
    load_all()                              -> list[IncidentMemory]
    load_for_service(service, limit)        -> list[IncidentMemory]
    load_recent(limit)                      -> list[IncidentMemory]
    exists(incident_id)                     -> bool
"""
from __future__ import annotations

import json
from pathlib import Path

from src.intelligence.incident_memory.incident_schema import IncidentMemory

_STORE_PATH = Path("artifacts/incident_memory/incidents.jsonl")


# ── Public API ────────────────────────────────────────────────────────────────

def save(incident: IncidentMemory) -> None:
    """Append an IncidentMemory record to the store. Creates file if needed."""
    _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _STORE_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(incident.to_dict()) + "\n")


def load_all(store_path: Path | None = None) -> list[IncidentMemory]:
    """Load all records from the store. Returns [] if file missing or corrupt."""
    path = store_path or _STORE_PATH
    if not path.exists():
        return []
    records: list[IncidentMemory] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(IncidentMemory.from_dict(json.loads(line)))
            except Exception:
                continue   # skip corrupt lines
    except Exception:
        return []
    return records


def load_for_service(
    service: str,
    limit: int = 10,
    store_path: Path | None = None,
) -> list[IncidentMemory]:
    """
    Return the most recent incidents involving `service`.
    Matches on service OR root_service (substring).
    """
    all_records = load_all(store_path)
    relevant = [
        r for r in all_records
        if _involves(r, service)
    ]
    # Newest first
    relevant.sort(key=lambda r: r.created_at or "", reverse=True)
    return relevant[:limit]


def load_recent(
    limit: int = 20,
    store_path: Path | None = None,
) -> list[IncidentMemory]:
    """Return the most recently created incidents regardless of service."""
    all_records = load_all(store_path)
    all_records.sort(key=lambda r: r.created_at or "", reverse=True)
    return all_records[:limit]


def exists(incident_id: str, store_path: Path | None = None) -> bool:
    """Return True if an incident with this ID is already stored."""
    return any(r.incident_id == incident_id for r in load_all(store_path))


# ── Helpers ───────────────────────────────────────────────────────────────────

def _involves(record: IncidentMemory, service: str) -> bool:
    name = service.lower()
    svc  = (record.service or "").lower()
    root = (record.root_service or "").lower()
    return name in svc or svc in name or name in root or root in name
