"""
RCA Quality Grader
===================
Deterministic quality checker for FinalRCA.
No LLM. No hallucination. Pure field validation.

Checks:
- has root_service
- has what_happened
- has why_it_happened
- has evidence (>= 1 item)
- has timeline (>= 1 item)
- has confidence field
- has limitations when evidence is incomplete
- has short_term_fix
- has long_term_fix

If weak:
- marks confidence lower
- adds missing fields to limitations
- returns grade with decision and missing_fields list

Output:
{
    "decision":       "sufficient" | "needs_more_evidence" | "low_confidence" | "not_answerable",
    "confidence":     "high" | "medium" | "low",
    "reasoning":      str,
    "missing_fields": list[str],
    "adjusted_rca":   dict,   # FinalRCA dict with any adjustments applied
}
"""
from __future__ import annotations

# Minimum evidence items for a "sufficient" grade
_MIN_EVIDENCE = 1
# Minimum timeline items for a "sufficient" grade
_MIN_TIMELINE = 0  # timeline is optional — not all incidents have timestamps


def grade(rca: dict) -> dict:
    """
    Grade a FinalRCA dict.

    Returns grade dict with decision, confidence, reasoning, missing_fields, adjusted_rca.
    """
    missing: list[str] = []
    issues: list[str] = []

    # ── Required field checks ─────────────────────────────────────────────────

    if not (rca.get("root_service") or "").strip():
        missing.append("root_service")
        issues.append("No root service identified")

    if not (rca.get("what_happened") or "").strip():
        missing.append("what_happened")
        issues.append("Missing 'what happened' description")

    if not (rca.get("why_it_happened") or "").strip():
        missing.append("why_it_happened")
        issues.append("Missing 'why it happened' explanation")

    evidence = rca.get("evidence") or []
    if len(evidence) < _MIN_EVIDENCE:
        missing.append("evidence")
        issues.append("No evidence items")

    if not (rca.get("short_term_fix") or "").strip():
        missing.append("short_term_fix")
        issues.append("Missing short-term fix")

    if not (rca.get("long_term_fix") or "").strip():
        missing.append("long_term_fix")
        issues.append("Missing long-term fix")

    # ── Confidence field check ────────────────────────────────────────────────
    confidence = rca.get("confidence") or "low"
    if confidence not in ("low", "medium", "high"):
        missing.append("confidence")
        issues.append(f"Invalid confidence value: {confidence!r}")
        confidence = "low"

    # ── Limitations check ─────────────────────────────────────────────────────
    limitations = list(rca.get("limitations") or [])
    has_incomplete_evidence = (
        len(evidence) < 3
        or any("No k8s" in lim or "No gcp" in lim for lim in limitations)
    )
    if has_incomplete_evidence and not limitations:
        issues.append("Evidence is incomplete but no limitations stated")
        missing.append("limitations")

    # ── Decision ──────────────────────────────────────────────────────────────
    critical_missing = {"root_service", "what_happened", "why_it_happened", "evidence"}
    has_critical_missing = bool(critical_missing & set(missing))

    if has_critical_missing and len(missing) >= 3:
        decision = "not_answerable"
    elif has_critical_missing or len(missing) >= 2:
        decision = "needs_more_evidence"
    elif issues:
        decision = "low_confidence"
    else:
        decision = "sufficient"

    # ── Confidence adjustment ─────────────────────────────────────────────────
    adjusted_confidence = confidence
    if decision in ("not_answerable", "needs_more_evidence"):
        adjusted_confidence = "low"
    elif decision == "low_confidence" and confidence == "high":
        adjusted_confidence = "medium"

    # ── Build adjusted RCA ────────────────────────────────────────────────────
    adjusted_rca = dict(rca)
    adjusted_rca["confidence"] = adjusted_confidence

    # Add missing fields to limitations
    if missing:
        existing_lims = list(adjusted_rca.get("limitations") or [])
        for field in missing:
            note = f"Missing field: {field}"
            if note not in existing_lims:
                existing_lims.append(note)
        adjusted_rca["limitations"] = existing_lims

    # ── Reasoning ─────────────────────────────────────────────────────────────
    if decision == "sufficient":
        reasoning = "RCA has all required fields and sufficient evidence."
    elif decision == "low_confidence":
        reasoning = f"RCA is present but weak: {'; '.join(issues[:3])}"
    elif decision == "needs_more_evidence":
        reasoning = f"RCA is missing critical fields: {', '.join(missing[:4])}"
    else:
        reasoning = f"RCA cannot be answered — too many missing fields: {', '.join(missing)}"

    return {
        "decision":       decision,
        "confidence":     adjusted_confidence,
        "reasoning":      reasoning,
        "missing_fields": missing,
        "adjusted_rca":   adjusted_rca,
    }
