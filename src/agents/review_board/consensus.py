"""
Review Board Consensus
=======================
Assembles the full ReviewBoardResult from:
  - Agreement scoring (how many agents agree on root service)
  - Contradiction detection (conflicts between agents/evidence)
  - Evidence validation (missing evidence for claimed root cause)

Output contract:
{
    "consensus_root_service":      str,
    "agreement_score":             float,   # 0.0 – 1.0
    "contradictions":              list[dict],
    "missing_evidence":            list[dict],
    "final_confidence_adjustment": float,   # applied to confidence_engine score
    "high_confidence_blocked":     bool,    # True if high confidence is not allowed
    "block_reason":                str,     # why high confidence is blocked
    "board_summary":               str,     # human-readable one-paragraph summary
}

High confidence is blocked when:
  - agreement_score < _MIN_AGREEMENT_FOR_HIGH (0.60)
  - any major contradiction exists
  - any critical missing evidence exists

Confidence adjustment:
  - Sum of contradiction penalties (negative)
  - +0.05 if agreement_score >= 0.80 (strong consensus bonus)
  - Clamped to [-0.30, +0.10]
"""
from __future__ import annotations

from collections import Counter

from src.agents.review_board.contradiction_detector import detect as detect_contradictions
from src.agents.review_board.evidence_validator import validate as validate_evidence

# ── Thresholds ────────────────────────────────────────────────────────────────

_MIN_AGREEMENT_FOR_HIGH = 0.60   # agreement_score must be >= this for high confidence
_STRONG_CONSENSUS       = 0.80   # bonus applied above this threshold
_CONSENSUS_BONUS        = 0.05


# ── Public API ────────────────────────────────────────────────────────────────

def run_review_board(
    agent_findings: list[dict],
    ranked_evidence: list[dict],
    t0_candidate: dict | None = None,
    dependency_pivot_result: dict | None = None,
    confidence_result: dict | None = None,
) -> dict:
    """
    Run the Evidence Review Board.

    Returns a ReviewBoardResult dict.
    """
    t0    = t0_candidate or {}
    pivot = dependency_pivot_result or {}
    conf  = confidence_result or {}

    # ── 1. Agreement scoring ──────────────────────────────────────────────────
    consensus_service, agreement_score = _score_agreement(
        agent_findings, t0, pivot
    )

    # ── 2. Contradiction detection ────────────────────────────────────────────
    contradictions = detect_contradictions(
        agent_findings=agent_findings,
        ranked_evidence=ranked_evidence,
        t0_candidate=t0,
        dependency_pivot_result=pivot,
    )

    # ── 3. Evidence validation ────────────────────────────────────────────────
    root_cause = _extract_root_cause(agent_findings, t0, pivot)
    missing_evidence = validate_evidence(
        root_service=consensus_service,
        root_cause=root_cause,
        t0_signal=t0.get("t0_signal") or "",
        ranked_evidence=ranked_evidence,
        agent_findings=agent_findings,
    )

    # ── 4. Confidence adjustment ──────────────────────────────────────────────
    adjustment = _compute_adjustment(agreement_score, contradictions)

    # ── 5. High-confidence gate ───────────────────────────────────────────────
    blocked, block_reason = _check_high_confidence_gate(
        agreement_score, contradictions, missing_evidence
    )

    # ── 6. Board summary ──────────────────────────────────────────────────────
    summary = _build_summary(
        consensus_service, agreement_score, contradictions,
        missing_evidence, blocked, block_reason
    )

    return {
        "consensus_root_service":      consensus_service,
        "agreement_score":             round(agreement_score, 4),
        "contradictions":              contradictions,
        "missing_evidence":            missing_evidence,
        "final_confidence_adjustment": round(adjustment, 4),
        "high_confidence_blocked":     blocked,
        "block_reason":                block_reason,
        "board_summary":               summary,
    }


# ── Agreement scoring ─────────────────────────────────────────────────────────

def _score_agreement(
    agent_findings: list[dict],
    t0: dict,
    pivot: dict,
) -> tuple[str, float]:
    """
    Score how much agents agree on the root service.

    Votes:
      - Each agent's suspected_root_cause: 1 vote
      - T0 service: 1 vote (weight 1.5)
      - Pivot root_service: 1 vote (weight 1.5)

    Returns (consensus_service, agreement_score).
    """
    votes: Counter = Counter()

    # Agent votes
    for finding in agent_findings:
        rc = (finding.get("suspected_root_cause") or "").strip().lower()
        if rc and rc not in ("unknown", "none", ""):
            votes[rc] += 1

    # T0 vote (weighted)
    t0_svc = (t0.get("t0_service") or "").strip().lower()
    if t0_svc:
        votes[t0_svc] += 1.5

    # Pivot vote (weighted)
    piv_svc = (pivot.get("root_service") or "").strip().lower()
    if piv_svc:
        votes[piv_svc] += 1.5

    if not votes:
        return "", 0.0

    total_votes = sum(votes.values())
    top_service, top_votes = votes.most_common(1)[0]

    agreement_score = top_votes / total_votes if total_votes > 0 else 0.0
    return top_service, min(1.0, agreement_score)


# ── Confidence adjustment ─────────────────────────────────────────────────────

def _compute_adjustment(
    agreement_score: float,
    contradictions: list[dict],
) -> float:
    adjustment = 0.0

    # Penalty from contradictions
    for c in contradictions:
        adjustment -= float(c.get("confidence_penalty") or 0.0)

    # Bonus for strong consensus
    if agreement_score >= _STRONG_CONSENSUS:
        adjustment += _CONSENSUS_BONUS

    return max(-0.30, min(0.10, adjustment))


# ── High-confidence gate ──────────────────────────────────────────────────────

def _check_high_confidence_gate(
    agreement_score: float,
    contradictions: list[dict],
    missing_evidence: list[dict],
) -> tuple[bool, str]:
    """
    Return (blocked, reason).
    High confidence is blocked when any gate condition is met.
    """
    # Gate 1: Agreement too low
    if agreement_score < _MIN_AGREEMENT_FOR_HIGH:
        return True, (
            f"Agreement score {agreement_score:.0%} is below threshold "
            f"{_MIN_AGREEMENT_FOR_HIGH:.0%} — agents do not sufficiently agree"
        )

    # Gate 2: Major contradiction
    major = [c for c in contradictions if c.get("severity") == "major"]
    if major:
        return True, f"Major contradiction detected: {major[0].get('description', '')[:100]}"

    # Gate 3: Critical missing evidence
    critical = [m for m in missing_evidence if m.get("severity") == "critical"]
    if critical:
        return True, f"Critical missing evidence: {critical[0].get('expected', '')[:100]}"

    return False, ""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _extract_root_cause(
    agent_findings: list[dict],
    t0: dict,
    pivot: dict,
) -> str:
    """Extract the best available root cause description."""
    # Prefer T0 reason
    t0_reason = t0.get("reason") or ""
    if t0_reason and len(t0_reason) > 20:
        return t0_reason[:300]

    # Fall back to agent findings
    for finding in agent_findings:
        rc = finding.get("suspected_root_cause") or ""
        if rc and rc.lower() not in ("unknown", "none", ""):
            return rc[:300]

    return ""


def _build_summary(
    consensus_service: str,
    agreement_score: float,
    contradictions: list[dict],
    missing_evidence: list[dict],
    blocked: bool,
    block_reason: str,
) -> str:
    parts: list[str] = []

    if consensus_service:
        parts.append(
            f"Review board consensus: {consensus_service!r} "
            f"(agreement {agreement_score:.0%})"
        )
    else:
        parts.append("Review board: no consensus on root service")

    if contradictions:
        major = [c for c in contradictions if c.get("severity") == "major"]
        minor = [c for c in contradictions if c.get("severity") == "minor"]
        if major:
            parts.append(f"{len(major)} major contradiction(s) detected")
        if minor:
            parts.append(f"{len(minor)} minor contradiction(s) detected")

    if missing_evidence:
        critical = [m for m in missing_evidence if m.get("severity") == "critical"]
        if critical:
            parts.append(f"{len(critical)} critical evidence gap(s)")

    if blocked:
        parts.append(f"High confidence BLOCKED: {block_reason[:80]}")
    else:
        parts.append("High confidence gate: PASSED")

    return ". ".join(parts) + "."
