"""
Evidence Normalizer
====================
Input:  list[AgentFinding]  (or list[dict] from state)
Output: list[dict]  — flat, deduplicated, normalized EvidenceItem dicts

Rules:
- Flatten all finding.evidence lists
- Drop items with empty summary
- Normalize timestamp to ISO-8601 UTC (or None)
- Fill missing source from parent agent name
- Fill missing service from parsed_input fallback
- Clamp confidence to [0.0, 1.0]
- Deduplicate by: service + signal_type + timestamp_bucket(1min) + summary[:80]
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta


# ── Public API ────────────────────────────────────────────────────────────────

def normalize(
    findings: list[dict],
    fallback_service: str = "",
) -> list[dict]:
    """
    Flatten and normalize a list of AgentFinding dicts into EvidenceItem dicts.

    Args:
        findings: list of AgentFinding.model_dump() dicts
        fallback_service: used when evidence item has no service field

    Returns:
        Deduplicated, normalized list of evidence dicts ready for ranking.
    """
    flat: list[dict] = []
    seen: set[tuple] = set()

    for finding in findings:
        if not isinstance(finding, dict):
            continue

        agent = finding.get("agent") or ""
        finding_issue = finding.get("issue") or ""
        finding_rc = finding.get("suspected_root_cause") or ""
        finding_conf = finding.get("confidence") or "low"
        called_service = finding.get("called_service")

        evidence_list = finding.get("evidence") or []

        # If no evidence items but has an issue, synthesize one
        if not evidence_list and finding_issue:
            evidence_list = [{
                "source": agent,
                "summary": finding_issue,
                "signal_type": "unknown",
                "severity": "info",
                "confidence": _conf_str_to_float(finding_conf),
            }]

        for ev in evidence_list:
            if not isinstance(ev, dict):
                continue

            summary = (ev.get("summary") or "").strip()
            if not summary:
                continue

            source = ev.get("source") or agent or "unknown"
            service = ev.get("service") or fallback_service or ""
            namespace = ev.get("namespace") or ""
            raw_ts = ev.get("timestamp")
            ts = _normalize_timestamp(raw_ts)
            severity = _normalize_severity(ev.get("severity"))
            signal_type = _normalize_signal_type(ev.get("signal_type"))
            confidence = _clamp(ev.get("confidence"), 0.0, 1.0)
            raw_ref = ev.get("raw_ref") or ""

            # Dedup key: service + signal_type + 1-minute bucket + summary[:80]
            bucket = _timestamp_bucket(ts)
            key = (service, signal_type, bucket, summary[:80].lower())
            if key in seen:
                continue
            seen.add(key)

            flat.append({
                # Standard EvidenceItem fields
                "source":      source,
                "agent":       agent,
                "service":     service,
                "namespace":   namespace,
                "timestamp":   ts,
                "severity":    severity,
                "signal_type": signal_type,
                "signal":      signal_type,        # backward-compat alias
                "summary":     summary,
                "description": summary,            # backward-compat alias
                "raw_ref":     raw_ref,
                "confidence":  confidence,
                # Parent finding context
                "issue":                finding_issue,
                "suspected_root_cause": finding_rc,
                "called_service":       called_service,
            })

    return flat


# ── Helpers ───────────────────────────────────────────────────────────────────

_VALID_SEVERITIES = {"info", "warning", "error", "critical"}
_VALID_SIGNAL_TYPES = {
    "restart", "oom", "latency", "error_log",
    "deployment", "trace", "dependency", "config", "unknown",
}


def _normalize_severity(value) -> str:
    if not value or not isinstance(value, str):
        return "info"
    v = value.lower().strip()
    # Map legacy values
    if v in ("high", "medium"):
        return "error" if v == "high" else "warning"
    return v if v in _VALID_SEVERITIES else "info"


def _normalize_signal_type(value) -> str:
    if not value or not isinstance(value, str):
        return "unknown"
    v = value.lower().strip()
    return v if v in _VALID_SIGNAL_TYPES else "unknown"


def _normalize_timestamp(value) -> str | None:
    """Parse any timestamp string to ISO-8601 UTC. Returns None if unparseable."""
    if not value:
        return None
    try:
        ts = str(value).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def _timestamp_bucket(iso_ts: str | None) -> str:
    """Floor timestamp to 1-minute bucket for dedup. Returns '' if no timestamp."""
    if not iso_ts:
        return ""
    try:
        dt = datetime.fromisoformat(iso_ts)
        floored = dt.replace(second=0, microsecond=0)
        return floored.isoformat()
    except Exception:
        return ""


def _clamp(value, lo: float, hi: float) -> float:
    try:
        v = float(value)
        return max(lo, min(hi, v))
    except (TypeError, ValueError):
        return 0.5


def _conf_str_to_float(conf: str) -> float:
    return {"high": 0.85, "medium": 0.55, "low": 0.25}.get(conf, 0.25)
