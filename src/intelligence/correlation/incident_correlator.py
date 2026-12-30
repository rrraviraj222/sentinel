"""
Incident Correlator
====================
Correlates the current incident with recent incident memory to detect
whether multiple failures share a common root cause.

Correlation rules (each adds to the correlation score):
  R1  Same root service within time window          +0.35
  R2  Shared dependency chain services              +0.25
  R3  Same deployment hash (MR/commit)              +0.30
  R4  Same error signature (keyword overlap >= 50%) +0.20

Confidence thresholds:
  >= 0.60  →  "high"
  >= 0.35  →  "medium"
  <  0.35  →  "low"

Output:
{
    "related_incidents":      list[dict],   # correlated incident records
    "shared_root_service":    str,
    "shared_signals":         list[str],
    "blast_radius":           list[str],    # all affected services across incidents
    "correlation_confidence": str,          # "low" | "medium" | "high"
    "correlation_score":      float,
    "correlation_reasons":    list[str],
    "rca_note":               str,          # human-readable note for RCA
}
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, asdict

from src.intelligence.incident_memory.incident_schema import IncidentMemory
from src.intelligence.incident_memory.memory_store import load_recent, load_all

# ── Thresholds ────────────────────────────────────────────────────────────────

_HIGH_THRESHOLD   = 0.60
_MEDIUM_THRESHOLD = 0.35
_TIME_WINDOW_HOURS = 4    # look back this many hours for related incidents
_MIN_KEYWORD_JACCARD = 0.50   # minimum keyword overlap to count as same error signature


# ── Public API ────────────────────────────────────────────────────────────────

def correlate(
    service: str,
    root_service: str,
    signals: list[str],
    causal_chain: list[str],
    error_keywords: list[str],
    deployment_hash: str = "",
    time_window_hours: int = _TIME_WINDOW_HOURS,
    recent_incidents: list[IncidentMemory] | None = None,
    store_path=None,
) -> dict:
    """
    Correlate the current incident with recent incident memory.

    Args:
        service:           reported service name
        root_service:      resolved root service
        signals:           signal_type values from current evidence
        causal_chain:      ordered service names in causal chain
        error_keywords:    key error strings from evidence
        deployment_hash:   MR/commit hash if deployment-related
        time_window_hours: how far back to look for related incidents
        recent_incidents:  pre-loaded incidents (for testing / injection)
        store_path:        override store path (for testing)

    Returns:
        CorrelationResult dict.
    """
    candidates = recent_incidents if recent_incidents is not None else load_recent(
        limit=50, store_path=store_path
    )

    if not candidates:
        return _empty_result()

    current_signals  = set(s.lower() for s in (signals or []))
    current_chain    = set(s.lower() for s in (causal_chain or []))
    current_keywords = set(k.lower() for k in (error_keywords or []))
    root_lower       = (root_service or "").lower()
    deploy_lower     = (deployment_hash or "").lower()

    related: list[dict] = []

    for inc in candidates:
        score, reasons = _score_correlation(
            inc=inc,
            root_lower=root_lower,
            current_signals=current_signals,
            current_chain=current_chain,
            current_keywords=current_keywords,
            deploy_lower=deploy_lower,
            time_window_hours=time_window_hours,
        )
        if score >= _MEDIUM_THRESHOLD:
            related.append({
                "incident_id":    inc.incident_id,
                "service":        inc.service,
                "root_service":   inc.root_service,
                "t0_signal":      inc.t0_signal,
                "created_at":     inc.created_at,
                "correlation_score":   round(score, 4),
                "correlation_reasons": reasons,
            })

    if not related:
        return _empty_result()

    related.sort(key=lambda r: r["correlation_score"], reverse=True)

    # Aggregate across all related incidents
    shared_root   = _most_common_root(related, root_lower)
    shared_signals = _shared_signals(related, current_signals)
    blast_radius  = _compute_blast_radius(related, service, root_service)
    top_score     = related[0]["correlation_score"]
    confidence    = _level(top_score)
    rca_note      = _build_rca_note(related, shared_root, shared_signals, confidence)

    return {
        "related_incidents":      related[:5],
        "shared_root_service":    shared_root,
        "shared_signals":         shared_signals,
        "blast_radius":           blast_radius,
        "correlation_confidence": confidence,
        "correlation_score":      round(top_score, 4),
        "correlation_reasons":    related[0]["correlation_reasons"],
        "rca_note":               rca_note,
    }


# ── Scoring ───────────────────────────────────────────────────────────────────

def _score_correlation(
    inc: IncidentMemory,
    root_lower: str,
    current_signals: set[str],
    current_chain: set[str],
    current_keywords: set[str],
    deploy_lower: str,
    time_window_hours: int,
) -> tuple[float, list[str]]:
    score   = 0.0
    reasons: list[str] = []

    # R1: Same root service within time window
    inc_root = (inc.root_service or "").lower()
    if root_lower and inc_root and root_lower == inc_root:
        if _within_hours(inc.created_at, time_window_hours):
            score += 0.35
            reasons.append(f"same root service: {inc.root_service}")

    # R2: Shared dependency chain services
    inc_chain = set(s.lower() for s in (inc.causal_chain or []))
    if current_chain and inc_chain:
        jaccard = _jaccard(current_chain, inc_chain)
        if jaccard >= 0.30:
            score += 0.25 * jaccard
            overlap = current_chain & inc_chain
            reasons.append(f"shared dependency chain: {', '.join(sorted(overlap)[:3])}")

    # R3: Same deployment hash
    inc_deploy = (inc.deployment_hash or "").lower()
    if deploy_lower and inc_deploy and deploy_lower == inc_deploy:
        score += 0.30
        reasons.append(f"same deployment hash: {inc.deployment_hash}")

    # R4: Same error signature (keyword overlap)
    inc_keywords = set(k.lower() for k in (inc.error_keywords or []))
    if current_keywords and inc_keywords:
        jaccard = _jaccard(current_keywords, inc_keywords)
        if jaccard >= _MIN_KEYWORD_JACCARD:
            score += 0.20 * jaccard
            overlap = current_keywords & inc_keywords
            reasons.append(f"same error signature: {', '.join(sorted(overlap)[:3])}")

    return round(min(1.0, score), 4), reasons


# ── Aggregation helpers ───────────────────────────────────────────────────────

def _most_common_root(related: list[dict], current_root: str) -> str:
    roots = [r.get("root_service") or "" for r in related if r.get("root_service")]
    if current_root:
        roots.append(current_root)
    if not roots:
        return ""
    return Counter(roots).most_common(1)[0][0]


def _shared_signals(related: list[dict], current_signals: set[str]) -> list[str]:
    all_signals: Counter = Counter()
    for r in related:
        sig = r.get("t0_signal") or ""
        if sig:
            all_signals[sig] += 1
    for sig in current_signals:
        all_signals[sig] += 1
    # Return signals that appear in 2+ incidents
    return [sig for sig, count in all_signals.most_common() if count >= 2]


def _compute_blast_radius(
    related: list[dict],
    current_service: str,
    current_root: str,
) -> list[str]:
    """All unique services affected across correlated incidents."""
    services: set[str] = set()
    if current_service:
        services.add(current_service)
    if current_root:
        services.add(current_root)
    for r in related:
        if r.get("service"):
            services.add(r["service"])
        if r.get("root_service"):
            services.add(r["root_service"])
    return sorted(services)


def _build_rca_note(
    related: list[dict],
    shared_root: str,
    shared_signals: list[str],
    confidence: str,
) -> str:
    n = len(related)
    if n == 0:
        return ""

    parts = [f"This may be related to {n} other recent failure(s)"]

    if shared_root:
        parts.append(f"sharing root service {shared_root!r}")

    if shared_signals:
        sig_str = ", ".join(shared_signals[:3])
        parts.append(f"with shared signals: {sig_str}")

    ids = [r["incident_id"] for r in related[:3]]
    parts.append(f"({', '.join(ids)})")

    return " ".join(parts) + f". Correlation confidence: {confidence}."


# ── Helpers ───────────────────────────────────────────────────────────────────

def _within_hours(iso_ts: str, hours: int) -> bool:
    if not iso_ts:
        return False
    try:
        from datetime import datetime, timezone, timedelta
        ts = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        return (now - ts).total_seconds() <= hours * 3600
    except Exception:
        return True  # if we can't parse, assume within window


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _level(score: float) -> str:
    if score >= _HIGH_THRESHOLD:
        return "high"
    if score >= _MEDIUM_THRESHOLD:
        return "medium"
    return "low"


def _empty_result() -> dict:
    return {
        "related_incidents":      [],
        "shared_root_service":    "",
        "shared_signals":         [],
        "blast_radius":           [],
        "correlation_confidence": "low",
        "correlation_score":      0.0,
        "correlation_reasons":    [],
        "rca_note":               "",
    }
