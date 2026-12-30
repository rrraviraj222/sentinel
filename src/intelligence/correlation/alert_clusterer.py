"""
Alert Clusterer
================
Groups active alerts into clusters based on shared signals,
service, and time proximity.

An "alert" is any dict with at minimum:
    {
        "alert_id":   str,
        "service":    str,
        "signal":     str,   # signal_type
        "timestamp":  str,   # ISO-8601
        "severity":   str,   # optional
        "message":    str,   # optional
    }

Clustering rules (applied in order):
  1. Same root service → same cluster
  2. Same signal type + within time window → same cluster
  3. Same error keyword in message → same cluster

Output per cluster:
{
    "cluster_id":      str,
    "alerts":          list[str],   # alert_ids
    "services":        list[str],   # unique services in cluster
    "signals":         list[str],   # unique signal types
    "earliest":        str,         # ISO timestamp of first alert
    "latest":          str,         # ISO timestamp of last alert
    "span_minutes":    float,       # time span of cluster
    "cluster_reason":  str,         # why these were grouped
}
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


# ── Thresholds ────────────────────────────────────────────────────────────────

_TIME_WINDOW_MINUTES = 30   # alerts within this window may be related
_MIN_CLUSTER_SIZE    = 2    # minimum alerts to form a cluster


@dataclass
class AlertCluster:
    cluster_id:     str
    alerts:         list[str]   = field(default_factory=list)   # alert_ids
    services:       list[str]   = field(default_factory=list)
    signals:        list[str]   = field(default_factory=list)
    earliest:       str         = ""
    latest:         str         = ""
    span_minutes:   float       = 0.0
    cluster_reason: str         = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ── Public API ────────────────────────────────────────────────────────────────

def cluster_alerts(
    alerts: list[dict],
    time_window_minutes: int = _TIME_WINDOW_MINUTES,
) -> list[dict]:
    """
    Group alerts into clusters.

    Args:
        alerts:               list of alert dicts
        time_window_minutes:  max time gap between alerts in same cluster

    Returns:
        list of AlertCluster dicts, sorted by earliest timestamp.
        Only clusters with >= 2 alerts are returned.
    """
    if not alerts:
        return []

    # Normalise and sort by timestamp
    normalised = [_normalise(a) for a in alerts if a.get("alert_id") or a.get("service")]
    normalised.sort(key=lambda a: a.get("timestamp") or "")

    # Union-Find clustering
    n = len(normalised)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        parent[find(x)] = find(y)

    for i in range(n):
        for j in range(i + 1, n):
            a, b = normalised[i], normalised[j]
            reason = _should_cluster(a, b, time_window_minutes)
            if reason:
                union(i, j)

    # Group by cluster root
    groups: dict[int, list[int]] = {}
    for i in range(n):
        root = find(i)
        groups.setdefault(root, []).append(i)

    clusters: list[AlertCluster] = []
    for group_indices in groups.values():
        if len(group_indices) < _MIN_CLUSTER_SIZE:
            continue
        group_alerts = [normalised[i] for i in group_indices]
        cluster = _build_cluster(group_alerts)
        clusters.append(cluster)

    clusters.sort(key=lambda c: c.earliest or "")
    return [c.to_dict() for c in clusters]


# ── Clustering logic ──────────────────────────────────────────────────────────

def _should_cluster(a: dict, b: dict, window_minutes: int) -> str:
    """Return a reason string if two alerts should be in the same cluster, else ''."""

    # Rule 1: Same service
    svc_a = (a.get("service") or "").lower()
    svc_b = (b.get("service") or "").lower()
    if svc_a and svc_b and svc_a == svc_b:
        return f"same service: {svc_a}"

    # Rule 2: Same signal type + within time window
    sig_a = (a.get("signal") or "").lower()
    sig_b = (b.get("signal") or "").lower()
    if sig_a and sig_b and sig_a == sig_b:
        if _within_minutes(a.get("timestamp") or "", b.get("timestamp") or "", window_minutes):
            return f"same signal ({sig_a}) within {window_minutes}min window"

    # Rule 3: Shared error keyword in message
    kw_a = _extract_keywords(a.get("message") or "")
    kw_b = _extract_keywords(b.get("message") or "")
    shared = kw_a & kw_b
    if shared:
        return f"shared error keywords: {', '.join(sorted(shared)[:2])}"

    return ""


def _build_cluster(alerts: list[dict]) -> AlertCluster:
    alert_ids = [a.get("alert_id") or "" for a in alerts]
    services  = list(dict.fromkeys(a.get("service") or "" for a in alerts if a.get("service")))
    signals   = list(dict.fromkeys(a.get("signal") or "" for a in alerts if a.get("signal")))
    timestamps = sorted(a.get("timestamp") or "" for a in alerts if a.get("timestamp"))

    earliest = timestamps[0] if timestamps else ""
    latest   = timestamps[-1] if timestamps else ""
    span     = _span_minutes(earliest, latest)

    # Build cluster reason
    reasons: list[str] = []
    if len(set(a.get("service") or "" for a in alerts)) == 1:
        reasons.append(f"same service: {services[0]}")
    if len(set(a.get("signal") or "" for a in alerts)) == 1:
        reasons.append(f"same signal: {signals[0]}")
    if not reasons:
        reasons.append(f"{len(alerts)} alerts with shared characteristics")

    cluster_id = f"CLU-{earliest[:10]}-{services[0][:8] if services else 'unknown'}"

    return AlertCluster(
        cluster_id=cluster_id,
        alerts=alert_ids,
        services=services,
        signals=signals,
        earliest=earliest,
        latest=latest,
        span_minutes=round(span, 1),
        cluster_reason="; ".join(reasons),
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

_ERROR_KEYWORDS = {
    "oomkilled", "exit code 137", "crashloop", "connection refused",
    "timeout", "consumer disconnected", "memory limit", "tls", "cert",
    "deployment", "config change", "503", "502",
}


def _extract_keywords(message: str) -> set[str]:
    msg = message.lower()
    return {kw for kw in _ERROR_KEYWORDS if kw in msg}


def _normalise(alert: dict) -> dict:
    return {
        "alert_id":  alert.get("alert_id") or alert.get("id") or "",
        "service":   (alert.get("service") or "").strip().lower(),
        "signal":    (alert.get("signal") or alert.get("signal_type") or "").strip().lower(),
        "timestamp": alert.get("timestamp") or "",
        "severity":  alert.get("severity") or "",
        "message":   alert.get("message") or alert.get("summary") or "",
    }


def _within_minutes(ts_a: str, ts_b: str, minutes: int) -> bool:
    try:
        a = datetime.fromisoformat(ts_a.replace("Z", "+00:00"))
        b = datetime.fromisoformat(ts_b.replace("Z", "+00:00"))
        return abs((a - b).total_seconds()) <= minutes * 60
    except Exception:
        return False


def _span_minutes(ts_a: str, ts_b: str) -> float:
    try:
        a = datetime.fromisoformat(ts_a.replace("Z", "+00:00"))
        b = datetime.fromisoformat(ts_b.replace("Z", "+00:00"))
        return abs((b - a).total_seconds()) / 60
    except Exception:
        return 0.0
