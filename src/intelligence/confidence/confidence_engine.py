"""
Evidence-Based Confidence Engine
==================================
Calculates investigation confidence from evidence strength.

Confidence is NOT taken from LLM text.
It is calculated deterministically from:
  - Agent agreement
  - T0 / pivot alignment
  - Evidence count and signal quality
  - Known failure pattern match
  - Penalties for gaps and conflicts

Input:
    agent_findings        list[dict]
    ranked_evidence       list[dict]
    t0_candidate          dict
    dependency_pivot_result dict
    service_profile       dict | None   (ServiceProfile.to_dict())
    known_failure_match   dict | None   (PatternMatch from failure_patterns.py)
    budget_status         dict | None
    root_service          str           (resolved root service name)

Output:
{
    "score":    float,          # 0.0 – 1.0
    "level":    str,            # "low" | "medium" | "high"
    "reasons":  list[str],      # boost reasons that fired
    "penalties": list[str],     # penalty reasons that fired
}

Thresholds (from TODO spec):
    >= 0.80  →  high
    >= 0.55  →  medium
    <  0.55  →  low

Base score:
    0.30  (investigation ran but no strong signals yet)

Each rule adds or subtracts from the base.
Score is clamped to [0.0, 1.0] before thresholding.
"""
from __future__ import annotations

from src.intelligence.confidence.scoring_rules import (
    r01_k8s_gcp_agree,
    r02_t0_matches_pivot,
    r03_trace_failure_path,
    r04_deployment_time_match,
    r05_known_pattern_matched,
    r06_multi_evidence_same_root,
    r07_t0_high_confidence,
    r08_pivot_high_confidence,
    r09_multi_agent_corroboration,
    p01_only_weak_symptom,
    p02_no_timestamps,
    p03_no_dependency_path,
    p04_conflicting_root_services,
    p05_no_supporting_signals,
    p06_budget_stopped_early,
    p07_single_agent_only,
    p08_unknown_root_service,
)

# ── Thresholds ────────────────────────────────────────────────────────────────

_HIGH_THRESHOLD   = 0.80
_MEDIUM_THRESHOLD = 0.55
_BASE_SCORE       = 0.30


# ── Public API ────────────────────────────────────────────────────────────────

def calculate(
    agent_findings: list[dict],
    ranked_evidence: list[dict],
    t0_candidate: dict | None = None,
    dependency_pivot_result: dict | None = None,
    service_profile: dict | None = None,
    known_failure_match: dict | None = None,
    budget_status: dict | None = None,
    root_service: str = "",
) -> dict:
    """
    Calculate evidence-based confidence.

    Returns:
        {
            "score":     float,
            "level":     "low" | "medium" | "high",
            "reasons":   list[str],
            "penalties": list[str],
        }
    """
    t0      = t0_candidate or {}
    pivot   = dependency_pivot_result or {}
    budget  = budget_status or {}

    score    = _BASE_SCORE
    reasons:   list[str] = []
    penalties: list[str] = []

    # ── Boost rules ───────────────────────────────────────────────────────────

    for rule_fn, args in [
        (r01_k8s_gcp_agree,           (agent_findings,)),
        (r02_t0_matches_pivot,        (t0, pivot)),
        (r03_trace_failure_path,      (ranked_evidence,)),
        (r04_deployment_time_match,   (ranked_evidence, t0)),
        (r05_known_pattern_matched,   (known_failure_match,)),
        (r06_multi_evidence_same_root,(ranked_evidence, root_service)),
        (r07_t0_high_confidence,      (t0,)),
        (r08_pivot_high_confidence,   (pivot,)),
        (r09_multi_agent_corroboration,(agent_findings, root_service)),
    ]:
        delta, reason = rule_fn(*args)
        if delta > 0 and reason:
            score += delta
            reasons.append(reason)

    # ── Penalty rules ─────────────────────────────────────────────────────────

    for rule_fn, args in [
        (p01_only_weak_symptom,       (ranked_evidence,)),
        (p02_no_timestamps,           (ranked_evidence,)),
        (p03_no_dependency_path,      (pivot,)),
        (p04_conflicting_root_services,(agent_findings,)),
        (p05_no_supporting_signals,   (ranked_evidence,)),
        (p06_budget_stopped_early,    (budget,)),
        (p07_single_agent_only,       (agent_findings,)),
        (p08_unknown_root_service,    (root_service,)),
    ]:
        delta, reason = rule_fn(*args)
        if delta < 0 and reason:
            score += delta   # delta is negative
            penalties.append(reason)

    # ── Clamp and threshold ───────────────────────────────────────────────────

    score = round(max(0.0, min(1.0, score)), 4)
    level = _level(score)

    return {
        "score":     score,
        "level":     level,
        "reasons":   reasons,
        "penalties": penalties,
    }


def level_from_score(score: float) -> str:
    """Convert a raw score to a confidence level string."""
    return _level(score)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _level(score: float) -> str:
    if score >= _HIGH_THRESHOLD:
        return "high"
    if score >= _MEDIUM_THRESHOLD:
        return "medium"
    return "low"
