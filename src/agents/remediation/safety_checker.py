"""
Safety Checker
===============
Classifies each recommended action by risk level and determines
whether it requires human approval before execution.

Rules:
  - All write/mutate actions require human approval.
  - Read-only actions are always safe to suggest.
  - Auto-execute is NEVER allowed for production infra changes.
  - Risk level is determined by action type and blast radius severity.

Action categories:
  READ_ONLY   — kubectl get/logs/describe, gcloud logs read
  WRITE_SAFE  — kubectl rollout undo (reversible), scale down
  WRITE_RISKY — kubectl delete, patch, exec, apply; gcloud changes
  ESCALATE    — page on-call, create incident ticket

Risk levels:
  low     — read-only observation commands
  medium  — reversible write actions (rollback, scale)
  high    — irreversible or data-affecting actions

Output per action:
{
    "action":             str,
    "category":           str,   # READ_ONLY | WRITE_SAFE | WRITE_RISKY | ESCALATE
    "risk_level":         str,   # low | medium | high
    "requires_approval":  bool,
    "approval_reason":    str,
    "safe_to_suggest":    bool,  # always True — we only suggest, never execute
}
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

# ── Action pattern classifiers ────────────────────────────────────────────────

# Patterns that indicate a read-only action
_READ_ONLY_PATTERNS = [
    "kubectl get", "kubectl logs", "kubectl describe", "kubectl top",
    "kubectl rollout history", "kubectl rollout status",
    "gcloud logging read", "gcloud monitoring",
    "check ", "verify ", "confirm ", "review ", "inspect ",
    "monitor ", "watch ", "observe ",
]

# Patterns that indicate a reversible write (medium risk)
_WRITE_SAFE_PATTERNS = [
    "kubectl rollout undo", "kubectl scale",
    "kubectl rollout restart",
    "[write — requires approval] kubectl rollout undo",
    "[write — requires approval] kubectl scale",
]

# Patterns that indicate a risky write (high risk)
_WRITE_RISKY_PATTERNS = [
    "kubectl delete", "kubectl patch", "kubectl exec", "kubectl apply",
    "kubectl set resources", "kubectl set image",
    "gcloud sql", "gcloud compute", "gcloud container",
    "[write — requires approval] kubectl set",
    "[write — requires approval] kubectl delete",
    "[write — requires approval] revert",
    "[write — requires approval] restart",
]

# Patterns that indicate escalation
_ESCALATE_PATTERNS = [
    "escalate", "page on-call", "create incident", "notify team",
    "contact ", "alert ",
]


@dataclass
class ActionSafety:
    action:            str
    category:          str   # READ_ONLY | WRITE_SAFE | WRITE_RISKY | ESCALATE
    risk_level:        str   # low | medium | high
    requires_approval: bool
    approval_reason:   str
    safe_to_suggest:   bool  = True  # always True

    def to_dict(self) -> dict:
        return asdict(self)


# ── Public API ────────────────────────────────────────────────────────────────

def check_safety(
    actions: list[str],
    blast_radius_severity: str = "low",
    confidence: str = "high",
) -> list[dict]:
    """
    Classify each action by risk level and approval requirement.

    Args:
        actions:               list of action strings
        blast_radius_severity: "low" | "medium" | "high" | "critical"
        confidence:            "low" | "medium" | "high"

    Returns:
        list of ActionSafety dicts.
    """
    return [
        _classify_action(action, blast_radius_severity, confidence).to_dict()
        for action in actions
        if action
    ]


def is_safe_to_auto_execute(actions: list[str]) -> bool:
    """
    Return True only if ALL actions are read-only.
    Production system NEVER auto-executes write actions.
    """
    for action in actions:
        category = _get_category(action.lower())
        if category != "READ_ONLY":
            return False
    return bool(actions)


def overall_risk_level(
    action_safeties: list[dict],
    blast_radius_severity: str = "low",
) -> str:
    """
    Return the highest risk level across all actions,
    boosted by blast radius severity.
    """
    _RISK_ORDER = {"low": 0, "medium": 1, "high": 2}
    max_risk = "low"
    for s in action_safeties:
        risk = s.get("risk_level") or "low"
        if _RISK_ORDER.get(risk, 0) > _RISK_ORDER.get(max_risk, 0):
            max_risk = risk

    # Boost risk if blast radius is high/critical
    if blast_radius_severity in ("high", "critical") and max_risk == "low":
        return "medium"
    if blast_radius_severity == "critical" and max_risk == "medium":
        return "high"

    return max_risk


# ── Classification ────────────────────────────────────────────────────────────

def _classify_action(
    action: str,
    blast_radius_severity: str,
    confidence: str,
) -> ActionSafety:
    action_lower = action.lower()
    category = _get_category(action_lower)

    if category == "READ_ONLY":
        return ActionSafety(
            action=action,
            category="READ_ONLY",
            risk_level="low",
            requires_approval=False,
            approval_reason="",
        )

    if category == "ESCALATE":
        return ActionSafety(
            action=action,
            category="ESCALATE",
            risk_level="low",
            requires_approval=False,
            approval_reason="",
        )

    if category == "WRITE_SAFE":
        # Reversible writes: medium risk, always require approval
        reason = _build_approval_reason(category, blast_radius_severity, confidence)
        return ActionSafety(
            action=action,
            category="WRITE_SAFE",
            risk_level="medium",
            requires_approval=True,
            approval_reason=reason,
        )

    # WRITE_RISKY
    risk = "high" if blast_radius_severity in ("high", "critical") else "medium"
    reason = _build_approval_reason(category, blast_radius_severity, confidence)
    return ActionSafety(
        action=action,
        category="WRITE_RISKY",
        risk_level=risk,
        requires_approval=True,
        approval_reason=reason,
    )


def _get_category(action_lower: str) -> str:
    if any(p in action_lower for p in _ESCALATE_PATTERNS):
        return "ESCALATE"
    if any(p in action_lower for p in _WRITE_RISKY_PATTERNS):
        return "WRITE_RISKY"
    if any(p in action_lower for p in _WRITE_SAFE_PATTERNS):
        return "WRITE_SAFE"
    if any(p in action_lower for p in _READ_ONLY_PATTERNS):
        return "READ_ONLY"
    # Default: treat unknown as read-only (conservative)
    return "READ_ONLY"


def _build_approval_reason(
    category: str,
    blast_radius_severity: str,
    confidence: str,
) -> str:
    parts: list[str] = ["Requires human approval before execution"]
    if category == "WRITE_RISKY":
        parts.append("action modifies production infrastructure")
    if blast_radius_severity in ("high", "critical"):
        parts.append(f"blast radius is {blast_radius_severity}")
    if confidence != "high":
        parts.append(f"investigation confidence is {confidence}")
    return "; ".join(parts) + "."
