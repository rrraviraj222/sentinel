"""
Timeline Builder
=================
Input:  list[dict]  — ranked evidence from ranker.py
Output: list[dict]  — clean timeline items sorted by timestamp ascending

Each timeline item:
{
    "timestamp": str,
    "service":   str,
    "event":     str,
    "source":    str,
    "severity":  str,
    "temporal_role": str,  # "root_event" | "propagation" | "downstream_cascade" | "recovery"
}

Rules:
- Only include items that have a timestamp
- Sort ascending (earliest first)
- Group related signals: same service + same 1-minute bucket → one entry
- Prefer higher-ranked item as the representative when grouping
- Cap at 50 timeline items to keep RCA readable
- Classify each event's temporal role relative to T0
"""
from __future__ import annotations

from datetime import datetime, timezone

_MAX_TIMELINE_ITEMS = 50

# Temporal role constants
ROLE_ROOT_EVENT = "root_event"
ROLE_PROPAGATION = "propagation"
ROLE_DOWNSTREAM_CASCADE = "downstream_cascade"
ROLE_RECOVERY = "recovery"
ROLE_UNKNOWN = "unknown"

# Signals that indicate root-cause events
from src.incidents.incident_config import ROOT_CAUSE_SIGNALS
_ROOT_SIGNALS = ROOT_CAUSE_SIGNALS

# Signals that indicate recovery
_RECOVERY_SIGNALS = {"recovery", "healthy", "resolved", "scaled", "restarted"}


# ── Public API ────────────────────────────────────────────────────────────────

def build(ranked_evidence: list[dict], t0_candidate: dict | None = None) -> list[dict]:
    """
    Build a clean, sorted, grouped timeline from ranked evidence.
    Classifies each event's temporal role relative to T0.

    Args:
        ranked_evidence: output of ranker.rank() — items with rank_score
        t0_candidate: optional T0 detection result for temporal classification

    Returns:
        list of timeline item dicts, sorted by timestamp ascending
    """
    # 1. Keep only items with a timestamp
    with_ts = [ev for ev in ranked_evidence if ev.get("timestamp")]

    # 2. Sort ascending by timestamp
    with_ts.sort(key=lambda ev: _parse_ts(ev["timestamp"]) or _epoch())

    # 3. Group by (service, 1-minute bucket) — keep highest-ranked per group
    groups: dict[tuple, dict] = {}
    for ev in with_ts:
        bucket = _minute_bucket(ev["timestamp"])
        service = ev.get("service") or ""
        key = (service, bucket)
        existing = groups.get(key)
        if existing is None or ev.get("rank_score", 0) > existing.get("rank_score", 0):
            groups[key] = ev

    # 4. Determine T0 anchor for temporal classification
    t0_ts = None
    t0_service = ""
    if t0_candidate:
        t0_ts_str = t0_candidate.get("t0_timestamp")
        if t0_ts_str:
            t0_ts = _parse_ts(t0_ts_str)
        t0_service = t0_candidate.get("t0_service") or ""

    # 5. Convert to clean timeline items with temporal roles
    timeline: list[dict] = []
    for ev in groups.values():
        temporal_role = _classify_temporal_role(ev, t0_ts, t0_service)
        timeline.append({
            "timestamp": ev["timestamp"],
            "service":   ev.get("service") or "",
            "event":     _build_event_text(ev),
            "source":    ev.get("source") or ev.get("agent") or "unknown",
            "severity":  ev.get("severity") or "info",
            "temporal_role": temporal_role,
        })

    # 6. Sort ascending again after grouping
    timeline.sort(key=lambda t: _parse_ts(t["timestamp"]) or _epoch())

    return timeline[:_MAX_TIMELINE_ITEMS]


# ── Temporal Classification ───────────────────────────────────────────────────

def _classify_temporal_role(
    ev: dict,
    t0_ts: datetime | None,
    t0_service: str,
) -> str:
    """
    Classify an event's temporal role relative to T0.

    Logic:
    - If event IS the T0 event (same service + same minute + root signal) → root_event
    - If event is within 2 minutes AFTER T0 on the SAME service → propagation
    - If event is >2 minutes after T0 OR on a DIFFERENT service → downstream_cascade
    - If event contains recovery signals → recovery
    - If no T0 available → classify by signal type alone
    """
    ev_ts_str = ev.get("timestamp") or ""
    ev_service = (ev.get("service") or "").lower()
    ev_signal = (ev.get("signal_type") or ev.get("signal") or "").lower()
    ev_summary = (ev.get("summary") or ev.get("description") or "").lower()

    # Check for recovery signals
    if any(kw in ev_signal or kw in ev_summary for kw in _RECOVERY_SIGNALS):
        return ROLE_RECOVERY

    # If no T0 anchor, classify by signal type
    if t0_ts is None:
        if ev_signal in _ROOT_SIGNALS or any(kw in ev_summary for kw in _ROOT_SIGNALS):
            return ROLE_ROOT_EVENT
        return ROLE_UNKNOWN

    ev_ts = _parse_ts(ev_ts_str)
    if ev_ts is None:
        return ROLE_UNKNOWN

    # Calculate time delta from T0
    delta_seconds = (ev_ts - t0_ts).total_seconds()

    # Same service as T0
    if ev_service == t0_service.lower():
        # At or before T0 timestamp with root signal → root_event
        if delta_seconds <= 60 and (ev_signal in _ROOT_SIGNALS or any(kw in ev_summary for kw in _ROOT_SIGNALS)):
            return ROLE_ROOT_EVENT
        # Within 2 minutes of T0 on same service → propagation
        if 0 <= delta_seconds <= 120:
            return ROLE_PROPAGATION
        # Before T0 → could be a precursor (also root)
        if delta_seconds < 0 and ev_signal in _ROOT_SIGNALS:
            return ROLE_ROOT_EVENT

    # Different service or late in timeline → downstream cascade
    if delta_seconds > 120:
        return ROLE_DOWNSTREAM_CASCADE

    # Different service, within 2 minutes — likely propagation
    if delta_seconds >= 0 and ev_service != t0_service.lower():
        return ROLE_DOWNSTREAM_CASCADE

    # Before T0 on different service → might be the true root
    if delta_seconds < 0 and ev_signal in _ROOT_SIGNALS:
        return ROLE_ROOT_EVENT

    return ROLE_PROPAGATION


# ── Helpers ───────────────────────────────────────────────────────────────────

def _build_event_text(ev: dict) -> str:
    """Build a concise event description from evidence fields."""
    signal = ev.get("signal_type") or ev.get("signal") or ""
    summary = ev.get("summary") or ev.get("description") or ""
    service = ev.get("service") or ""

    # Primary: signal + summary (structured evidence items)
    if signal and signal != "unknown" and summary:
        return f"[{signal.upper()}] {summary}"[:200]
    if summary:
        return summary[:200]

    # Fallback: try issue/suspected_root_cause (from agent findings)
    issue = ev.get("issue") or ""
    if issue:
        prefix = f"[{signal.upper()}] " if signal and signal != "unknown" else ""
        return f"{prefix}{issue}"[:200]

    root_cause = ev.get("suspected_root_cause") or ""
    if root_cause:
        return root_cause[:200]

    # Fallback: try nested evidence items for the first meaningful summary
    nested_evidence = ev.get("evidence") or []
    if isinstance(nested_evidence, list):
        for nested in nested_evidence:
            if isinstance(nested, dict):
                nested_summary = nested.get("summary") or ""
                nested_signal = nested.get("signal_type") or ""
                if nested_summary:
                    prefix = f"[{nested_signal.upper()}] " if nested_signal and nested_signal != "unknown" else ""
                    return f"{prefix}{nested_summary}"[:200]

    # Last resort
    if signal and signal != "unknown":
        return f"{service}: {signal}" if service else signal
    return "unknown event"


def _minute_bucket(iso_ts: str) -> str:
    """Floor timestamp to 1-minute bucket string."""
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return dt.replace(second=0, microsecond=0).isoformat()
    except Exception:
        return iso_ts


def _parse_ts(iso_ts: str):
    try:
        return datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    except Exception:
        return None


def _epoch():
    return datetime(1970, 1, 1, tzinfo=timezone.utc)
