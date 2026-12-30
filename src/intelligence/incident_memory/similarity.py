"""
Incident Similarity
====================
Multi-dimension similarity scoring between a current incident
and stored IncidentMemory records.

Dimensions (weighted):
    service match          0.20  — same reported service
    root_service match     0.25  — same root service (strongest signal)
    signal overlap         0.20  — Jaccard overlap of signal_type sets
    t0_signal match        0.10  — same T0 signal type
    causal_chain overlap   0.10  — shared services in causal chain
    failure_pattern match  0.10  — same known failure pattern
    error_keyword overlap  0.05  — shared error keywords

Total weight: 1.00

Thresholds:
    >= 0.70  →  "high"   similarity
    >= 0.45  →  "medium" similarity
    <  0.45  →  "low"    similarity (excluded from results by default)

Output per match:
{
    "incident_id":    str,
    "service":        str,
    "root_service":   str,
    "root_cause":     str,
    "t0_signal":      str,
    "fix_applied":    str,
    "confidence":     str,
    "created_at":     str,
    "similarity_score": float,
    "similarity_level": "low" | "medium" | "high",
    "match_reasons":  list[str],
    "context_note":   str,   # human-readable note for RCA
}

Important:
Similar incidents are SUPPORTING CONTEXT only.
They must never be used as the sole proof of root cause.
"""
from __future__ import annotations

from src.intelligence.incident_memory.incident_schema import IncidentMemory
from src.intelligence.incident_memory.memory_store import load_all, load_for_service

# ── Weights ───────────────────────────────────────────────────────────────────

_W_SERVICE         = 0.20
_W_ROOT_SERVICE    = 0.25
_W_SIGNALS         = 0.20
_W_T0_SIGNAL       = 0.10
_W_CAUSAL_CHAIN    = 0.10
_W_FAILURE_PATTERN = 0.10
_W_ERROR_KEYWORDS  = 0.05

_HIGH_THRESHOLD   = 0.70
_MEDIUM_THRESHOLD = 0.45

_MAX_RESULTS = 5


# ── Public API ────────────────────────────────────────────────────────────────

def find_similar(
    service: str,
    signals: list[str],
    t0_signal: str = "",
    root_service: str = "",
    causal_chain: list[str] | None = None,
    failure_pattern: str = "",
    error_keywords: list[str] | None = None,
    min_similarity: float = _MEDIUM_THRESHOLD,
    limit: int = _MAX_RESULTS,
    store_path=None,
) -> list[dict]:
    """
    Find similar past incidents for the current investigation.

    Args:
        service:         reported service name
        signals:         list of signal_type strings from current evidence
        t0_signal:       T0 signal type (oom, deployment, latency, ...)
        root_service:    resolved root service (from pivot)
        causal_chain:    ordered list of service names in causal chain
        failure_pattern: matched failure pattern name
        error_keywords:  key error strings from evidence
        min_similarity:  minimum score to include in results
        limit:           max results to return

    Returns:
        list of match dicts sorted by similarity_score desc.
        Empty list if no matches above threshold.
    """
    candidates = load_all(store_path)
    if not candidates:
        return []

    current = _CurrentIncident(
        service=service,
        signals=set(s.lower() for s in (signals or [])),
        t0_signal=(t0_signal or "").lower(),
        root_service=(root_service or "").lower(),
        causal_chain=[s.lower() for s in (causal_chain or [])],
        failure_pattern=(failure_pattern or "").lower(),
        error_keywords=set(k.lower() for k in (error_keywords or [])),
    )

    scored: list[dict] = []
    for record in candidates:
        score, reasons = _score(current, record)
        if score < min_similarity:
            continue
        scored.append(_build_match(record, score, reasons))

    scored.sort(key=lambda m: m["similarity_score"], reverse=True)
    return scored[:limit]


def score_pair(current: dict, stored: IncidentMemory) -> float:
    """
    Score similarity between a current-incident dict and a stored record.
    Returns a float in [0.0, 1.0].
    Used by tests and evaluation scripts.
    """
    c = _CurrentIncident(
        service=(current.get("service") or "").lower(),
        signals=set(s.lower() for s in (current.get("signals") or [])),
        t0_signal=(current.get("t0_signal") or "").lower(),
        root_service=(current.get("root_service") or "").lower(),
        causal_chain=[s.lower() for s in (current.get("causal_chain") or [])],
        failure_pattern=(current.get("failure_pattern") or "").lower(),
        error_keywords=set(k.lower() for k in (current.get("error_keywords") or [])),
    )
    score, _ = _score(c, stored)
    return score


# ── Internal types ────────────────────────────────────────────────────────────

class _CurrentIncident:
    __slots__ = (
        "service", "signals", "t0_signal", "root_service",
        "causal_chain", "failure_pattern", "error_keywords",
    )

    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


# ── Scoring ───────────────────────────────────────────────────────────────────

def _score(
    current: _CurrentIncident,
    stored: IncidentMemory,
) -> tuple[float, list[str]]:
    """Return (score, reasons) for a stored record vs current incident."""
    score   = 0.0
    reasons: list[str] = []

    # Service match
    if current.service and stored.service:
        if current.service.lower() == stored.service.lower():
            score += _W_SERVICE
            reasons.append(f"same service: {stored.service}")
        elif current.service.lower() in stored.service.lower():
            score += _W_SERVICE * 0.5
            reasons.append(f"partial service match: {stored.service}")

    # Root service match (strongest signal)
    if current.root_service and stored.root_service:
        if current.root_service == stored.root_service.lower():
            score += _W_ROOT_SERVICE
            reasons.append(f"same root service: {stored.root_service}")
        elif current.root_service in stored.root_service.lower():
            score += _W_ROOT_SERVICE * 0.5
            reasons.append(f"partial root service match: {stored.root_service}")

    # Signal overlap (Jaccard)
    stored_signals = set(s.lower() for s in (stored.signals or []))
    if current.signals and stored_signals:
        jaccard = _jaccard(current.signals, stored_signals)
        if jaccard > 0:
            score += _W_SIGNALS * jaccard
            overlap = current.signals & stored_signals
            reasons.append(f"signal overlap ({jaccard:.0%}): {', '.join(sorted(overlap)[:3])}")

    # T0 signal match
    if current.t0_signal and stored.t0_signal:
        if current.t0_signal == stored.t0_signal.lower():
            score += _W_T0_SIGNAL
            reasons.append(f"same T0 signal: {stored.t0_signal}")

    # Causal chain overlap
    stored_chain = set(s.lower() for s in (stored.causal_chain or []))
    current_chain = set(current.causal_chain)
    if current_chain and stored_chain:
        jaccard = _jaccard(current_chain, stored_chain)
        if jaccard > 0:
            score += _W_CAUSAL_CHAIN * jaccard
            overlap = current_chain & stored_chain
            reasons.append(f"causal chain overlap: {', '.join(sorted(overlap)[:2])}")

    # Failure pattern match
    if current.failure_pattern and stored.failure_pattern:
        if current.failure_pattern == stored.failure_pattern.lower():
            score += _W_FAILURE_PATTERN
            reasons.append(f"same failure pattern: {stored.failure_pattern}")

    # Error keyword overlap
    stored_kw = set(k.lower() for k in (stored.error_keywords or []))
    if current.error_keywords and stored_kw:
        jaccard = _jaccard(current.error_keywords, stored_kw)
        if jaccard > 0:
            score += _W_ERROR_KEYWORDS * jaccard
            overlap = current.error_keywords & stored_kw
            reasons.append(f"error keyword overlap: {', '.join(sorted(overlap)[:2])}")

    return round(min(1.0, score), 4), reasons


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


def _level(score: float) -> str:
    if score >= _HIGH_THRESHOLD:
        return "high"
    if score >= _MEDIUM_THRESHOLD:
        return "medium"
    return "low"


def _build_match(record: IncidentMemory, score: float, reasons: list[str]) -> dict:
    level = _level(score)
    context_note = _build_context_note(record, score, level)
    return {
        "incident_id":      record.incident_id,
        "service":          record.service,
        "root_service":     record.root_service,
        "root_cause":       record.root_cause,
        "t0_signal":        record.t0_signal,
        "fix_applied":      record.fix_applied,
        "confidence":       record.confidence,
        "created_at":       record.created_at,
        "failure_pattern":  record.failure_pattern,
        "similarity_score": score,
        "similarity_level": level,
        "match_reasons":    reasons,
        "context_note":     context_note,
    }


def _build_context_note(record: IncidentMemory, score: float, level: str) -> str:
    """
    Build a human-readable context note for the RCA.

    Example:
    "Similar to INC-123 (high similarity): catalog-api OOMKilled after memory growth.
     Fix applied: Increased memory limit to 1Gi."
    """
    parts = [f"Similar to {record.incident_id} ({level} similarity)"]

    if record.root_service and record.t0_signal:
        parts.append(
            f"{record.root_service} {record.t0_signal.upper()}"
        )
    elif record.root_cause:
        parts.append(record.root_cause[:100])

    if record.fix_applied:
        parts.append(f"Fix applied: {record.fix_applied[:100]}")

    note = ": ".join(parts[:2])
    if record.fix_applied:
        note += f". {parts[-1]}"

    return note + " (supporting context only — not final proof)."
