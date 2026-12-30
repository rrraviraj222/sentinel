"""
Human Handoff
==============
Builds a structured handoff note for the on-call engineer.

The handoff note is included in the final RCA when:
  - confidence is low (always escalate)
  - escalation_needed is True (from runbook)
  - similar incidents exist with high similarity

The note is ALWAYS read-only context — it never issues commands.
It tells the engineer:
  1. What the system found
  2. What it is NOT sure about
  3. What to check next
  4. Whether a similar incident has a known fix

Input:
    confidence          str   "low" | "medium" | "high"
    escalation_needed   bool
    escalation_reason   str
    root_service        str
    root_cause          str
    limitations         list[str]
    similar_incidents   list[dict]   (from incident memory)
    runbook             dict         (from runbook_generator)

Output (HandoffNote dict):
{
    "escalation_needed":  bool,
    "escalation_reason":  str,
    "handoff_summary":    str,   # 2-3 sentence summary for the engineer
    "what_is_known":      str,
    "what_is_uncertain":  str,
    "suggested_next":     list[str],
    "similar_incident":   str,   # context note from best match (or "")
    "severity_hint":      str,   # "P1" | "P2" | "P3" | ""
}
"""
from __future__ import annotations


def build_handoff(
    confidence: str,
    escalation_needed: bool,
    escalation_reason: str,
    root_service: str,
    root_cause: str,
    limitations: list[str] | None = None,
    similar_incidents: list[dict] | None = None,
    runbook: dict | None = None,
) -> dict:
    """
    Build a human handoff note for the on-call engineer.

    Returns a HandoffNote dict.
    """
    lims    = limitations or []
    similar = similar_incidents or []
    rb      = runbook or {}

    known     = _build_what_is_known(root_service, root_cause, confidence)
    uncertain = _build_what_is_uncertain(confidence, lims)
    suggested = _build_suggested_next(confidence, root_service, lims, rb)
    sim_note  = _best_similar_note(similar)
    severity  = _infer_severity(confidence, escalation_needed, lims)
    summary   = _build_summary(
        confidence, escalation_needed, root_service, root_cause, severity
    )

    return {
        "escalation_needed": escalation_needed,
        "escalation_reason": escalation_reason,
        "handoff_summary":   summary,
        "what_is_known":     known,
        "what_is_uncertain": uncertain,
        "suggested_next":    suggested,
        "similar_incident":  sim_note,
        "severity_hint":     severity,
    }


# ── Builders ──────────────────────────────────────────────────────────────────

def _build_summary(
    confidence: str,
    escalation_needed: bool,
    root_service: str,
    root_cause: str,
    severity: str,
) -> str:
    if confidence == "high" and not escalation_needed:
        return (
            f"Automated investigation completed with high confidence. "
            f"Root cause identified as {root_service}. "
            f"Immediate actions and verification steps are provided below."
        )

    if confidence == "medium":
        return (
            f"Automated investigation completed with medium confidence. "
            f"Root cause candidate is {root_service} — manual verification recommended. "
            f"Review the evidence and verification steps before applying any fix."
        )

    # low confidence or escalation needed
    sev_str = f" [{severity}]" if severity else ""
    return (
        f"Automated investigation{sev_str} requires human review — confidence is {confidence}. "
        f"Root cause candidate: {root_service or 'undetermined'}. "
        f"Please review the evidence and limitations before taking action."
    )


def _build_what_is_known(
    root_service: str,
    root_cause: str,
    confidence: str,
) -> str:
    parts: list[str] = []
    if root_service:
        parts.append(f"Root service candidate: {root_service}")
    if root_cause and len(root_cause) > 10:
        parts.append(f"Root cause: {root_cause[:200]}")
    if confidence:
        parts.append(f"Investigation confidence: {confidence}")
    return ". ".join(parts) + "." if parts else "No root cause identified."


def _build_what_is_uncertain(confidence: str, limitations: list[str]) -> str:
    parts: list[str] = []

    if confidence == "low":
        parts.append("Root cause is not confirmed — evidence is insufficient")

    if confidence == "medium":
        parts.append("Root cause is a candidate — corroboration from additional agents recommended")

    # Add specific limitations
    for lim in limitations[:3]:
        if lim and lim not in parts:
            parts.append(lim)

    return ". ".join(parts) + "." if parts else "No significant uncertainties identified."


def _build_suggested_next(
    confidence: str,
    root_service: str,
    limitations: list[str],
    runbook: dict,
) -> list[str]:
    steps: list[str] = []

    # Pull from runbook immediate_actions (read-only ones only)
    for action in (runbook.get("immediate_actions") or []):
        if "[WRITE" not in action:
            steps.append(action)
        if len(steps) >= 3:
            break

    # Add steps for missing evidence
    if any("No k8s" in lim for lim in limitations):
        steps.append(f"Collect K8s pod logs for {root_service}: kubectl logs -n <ns> -l app={root_service} --previous")
    if any("No gcp" in lim for lim in limitations):
        steps.append(f"Check GCP Cloud Logging for {root_service} with severity>=ERROR")
    if any("No code" in lim for lim in limitations):
        steps.append(f"Review recent MRs and deployments for {root_service}")

    # Low confidence → always suggest manual review
    if confidence == "low" and not steps:
        steps.append(f"Manually inspect {root_service} pod logs and events")
        steps.append("Review recent deployments and config changes")
        steps.append("Check dependency health for upstream services")

    return steps[:5]


def _best_similar_note(similar_incidents: list[dict]) -> str:
    """Return the context_note from the highest-similarity past incident."""
    if not similar_incidents:
        return ""
    best = max(similar_incidents, key=lambda m: m.get("similarity_score", 0))
    if best.get("similarity_score", 0) >= 0.45:
        return best.get("context_note") or ""
    return ""


def _infer_severity(
    confidence: str,
    escalation_needed: bool,
    limitations: list[str],
) -> str:
    """Infer a severity hint based on confidence and escalation need."""
    if escalation_needed and confidence == "low":
        return "P1"
    if escalation_needed or confidence == "low":
        return "P2"
    if confidence == "medium":
        return "P2"
    # High confidence, no escalation
    missing_agents = sum(1 for lim in limitations if lim.startswith("No "))
    if missing_agents >= 2:
        return "P2"
    return "P3"
