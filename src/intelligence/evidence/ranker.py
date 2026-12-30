"""
Evidence Ranker
================
Input:  list[dict]  — normalized EvidenceItem dicts from normalizer.py
Output: list[dict]  — same items with rank_score added, sorted desc

Ranking logic (from TODO spec):

Higher score for:
- OOMKilled / exit code 137
- CrashLoopBackOff / restart spike
- Deployment / config change
- Connection refused / DNS / cert failure
- First error in timeline (earliest timestamp)
- Evidence from multiple agents pointing to same service

Lower score for:
- Generic 503 / service unavailable
- Upstream timeout / deadline exceeded
- User-facing symptom without internal cause
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone


# ── Signal type base scores ───────────────────────────────────────────────────
# Root-cause signals score high; symptom signals score low.

_SIGNAL_BASE: dict[str, float] = {
    "oom":        0.95,
    "restart":    0.80,
    "deployment": 0.75,
    "config":     0.72,
    "dependency": 0.55,
    "latency":    0.45,
    "trace":      0.40,
    "error_log":  0.35,
    "unknown":    0.20,
}

# Severity multipliers
_SEVERITY_MULT: dict[str, float] = {
    "critical": 1.00,
    "error":    0.85,
    "warning":  0.65,
    "info":     0.35,
}

# Summary keyword boosts — applied on top of base score
_KEYWORD_BOOSTS: list[tuple[list[str], float]] = [
    # Strong root-cause signals
    (["oomkilled", "out of memory", "exit code 137", "memory limit exceeded"], +0.20),
    (["crashloopbackoff", "crash loop", "restart spike"],                       +0.18),
    (["deployment", "config change", "feature flag", "rollback"],               +0.15),
    (["connection refused", "econnrefused", "dns", "cert", "tls"],              +0.12),
    (["consumer disconnected", "consumer died", "worker stopped"],              +0.10),
    # Symptom penalties
    (["503", "service unavailable", "bad gateway"],                             -0.15),
    (["deadline exceeded", "upstream timeout", "grpc unavailable"],             -0.12),
    (["probe failed", "liveness", "readiness"],                                 -0.10),
    (["no data", "metrics unavailable", "telemetry gap"],                       -0.20),
]


# ── Public API ────────────────────────────────────────────────────────────────

def rank(evidence: list[dict]) -> list[dict]:
    """
    Score and sort evidence items.

    Adds rank_score, evidence_role to each item.
    Returns sorted list (highest score first).
    """
    if not evidence:
        return []

    # Count how many agents reported each service (multi-agent corroboration boost)
    service_agent_counts: Counter = Counter()
    for ev in evidence:
        svc = ev.get("service") or ""
        agent = ev.get("agent") or ev.get("source") or ""
        if svc and agent:
            service_agent_counts[svc] += 1

    # Find earliest timestamp for "first error" boost
    earliest_ts = _find_earliest_ts(evidence)

    scored = []
    for ev in evidence:
        if not isinstance(ev, dict):
            continue

        score = _score_item(ev, service_agent_counts, earliest_ts)
        role = _assign_role(score)

        scored.append({
            **ev,
            "rank_score":    round(score, 4),
            "evidence_role": role,
            # Keep backward-compat confidence_score alias
            "confidence_score": ev.get("confidence", 0.5),
        })

    scored.sort(key=lambda x: x["rank_score"], reverse=True)
    return scored


# ── Scoring ───────────────────────────────────────────────────────────────────

def _score_item(
    ev: dict,
    service_agent_counts: Counter,
    earliest_ts: str | None,
) -> float:
    signal_type = (ev.get("signal_type") or ev.get("signal") or "unknown").lower()
    severity = (ev.get("severity") or "info").lower()
    summary = (ev.get("summary") or ev.get("description") or "").lower()
    confidence_raw = ev.get("confidence") or 0.5
    if isinstance(confidence_raw, str):
        confidence = {"high": 0.85, "medium": 0.55, "low": 0.25}.get(confidence_raw.lower(), 0.5)
    else:
        confidence = float(confidence_raw)
    ts = ev.get("timestamp")
    service = ev.get("service") or ""

    # Base: signal type score × severity multiplier × confidence
    base = _SIGNAL_BASE.get(signal_type, 0.20)
    sev_mult = _SEVERITY_MULT.get(severity, 0.35)
    score = base * sev_mult * confidence

    # Keyword boosts/penalties on summary text
    for keywords, delta in _KEYWORD_BOOSTS:
        if any(kw in summary for kw in keywords):
            score += delta
            break  # only apply the first matching rule

    # Multi-agent corroboration: +0.10 if 2+ agents reported this service
    if service and service_agent_counts.get(service, 0) >= 2:
        score += 0.10

    # First-error boost: +0.08 if this is the earliest timestamped item
    if ts and ts == earliest_ts:
        score += 0.08

    return max(0.0, min(1.0, score))


def _assign_role(score: float) -> str:
    if score >= 0.70:
        return "root_cause"
    if score >= 0.45:
        return "contributing_factor"
    if score >= 0.25:
        return "symptom"
    return "noise"


def _find_earliest_ts(evidence: list[dict]) -> str | None:
    """Return the earliest non-None timestamp string in the list."""
    timestamps = [
        ev["timestamp"] for ev in evidence
        if ev.get("timestamp")
    ]
    if not timestamps:
        return None
    try:
        return min(timestamps, key=lambda t: datetime.fromisoformat(
            t.replace("Z", "+00:00")
        ))
    except Exception:
        return min(timestamps)
