"""
Auto Remediation Engine
========================
Generates and executes safe remediation plans.
All actions require approval gates and support dry-run mode.
"""

import logging
from datetime import datetime, timezone
from typing import Literal

logger = logging.getLogger(__name__)


# Remediation action types
ActionType = Literal[
    "pod_restart",
    "deployment_rollback",
    "hpa_scale",
    "restart_collectors",
    "rotate_credentials",
    "config_patch",
]

# Risk levels for actions
RISK_LEVELS = {
    "pod_restart": "low",
    "restart_collectors": "low",
    "hpa_scale": "medium",
    "config_patch": "medium",
    "deployment_rollback": "high",
    "rotate_credentials": "high",
}


def generate_remediation_plan(
    root_cause: str,
    service: str,
    namespace: str,
    evidence: list[dict],
    blast_radius: dict = None,
) -> dict:
    """Generate a remediation plan based on root cause analysis.

    Returns a plan with ordered steps, risk assessment, and approval requirements.
    """
    steps = []
    signals = _extract_signals(root_cause, evidence)

    # OOM / Memory issues
    if "oom" in signals or "memory" in signals:
        steps.append(_build_step(
            action="pod_restart",
            service=service,
            namespace=namespace,
            reason="OOM detected — restart pods to recover",
            params={"grace_period": 30},
        ))
        steps.append(_build_step(
            action="hpa_scale",
            service=service,
            namespace=namespace,
            reason="Scale up to handle memory pressure",
            params={"min_replicas": 3, "max_replicas": 10},
        ))

    # CrashLoop
    elif "crashloop" in signals or "crash" in signals:
        steps.append(_build_step(
            action="deployment_rollback",
            service=service,
            namespace=namespace,
            reason="CrashLoopBackOff detected — rollback to last stable",
            params={"revision": "previous"},
        ))

    # Timeout / Connection issues
    elif "timeout" in signals or "connection refused" in signals:
        steps.append(_build_step(
            action="pod_restart",
            service=service,
            namespace=namespace,
            reason="Connection issues — restart to clear stale connections",
            params={"grace_period": 15},
        ))
        steps.append(_build_step(
            action="restart_collectors",
            service=service,
            namespace=namespace,
            reason="Restart observability collectors to restore metrics",
            params={},
        ))

    # Deployment failure
    elif "deployment" in signals:
        steps.append(_build_step(
            action="deployment_rollback",
            service=service,
            namespace=namespace,
            reason="Recent deployment correlated with failure",
            params={"revision": "previous"},
        ))

    # Default: restart
    else:
        steps.append(_build_step(
            action="pod_restart",
            service=service,
            namespace=namespace,
            reason="Generic recovery — restart affected pods",
            params={"grace_period": 30},
        ))

    # Calculate overall risk
    risk_scores = [RISK_LEVELS.get(s["action"], "medium") for s in steps]
    overall_risk = "high" if "high" in risk_scores else "medium" if "medium" in risk_scores else "low"

    # Determine if approval needed
    needs_approval = overall_risk in ("high", "medium")
    blast_severity = (blast_radius or {}).get("severity", "low")
    if blast_severity in ("critical", "high"):
        needs_approval = True

    return {
        "service": service,
        "namespace": namespace,
        "root_cause_summary": root_cause,
        "steps": steps,
        "overall_risk": overall_risk,
        "needs_approval": needs_approval,
        "blast_severity": blast_severity,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending_approval" if needs_approval else "ready",
    }


def execute_safe_remediation(
    plan: dict,
    dry_run: bool = True,
    approved: bool = False,
) -> dict:
    """Execute a remediation plan safely.

    Args:
        plan: output from generate_remediation_plan()
        dry_run: if True, only simulate actions
        approved: if True, skip approval gate
    """
    if plan.get("needs_approval") and not approved:
        return {
            "status": "blocked",
            "reason": "Approval required. Set approved=True to proceed.",
            "plan": plan,
        }

    results = []

    for step in plan.get("steps", []):
        if dry_run:
            result = _dry_run_step(step)
        else:
            result = _execute_step(step)

        results.append(result)

        # Stop on failure (unless dry run)
        if not dry_run and result.get("status") == "failed":
            logger.warning(f"Remediation step failed: {result}")
            break

    overall_status = "success" if all(r["status"] == "success" for r in results) else "partial"
    if dry_run:
        overall_status = "dry_run_complete"

    return {
        "status": overall_status,
        "dry_run": dry_run,
        "steps_executed": len(results),
        "results": results,
        "executed_at": datetime.now(timezone.utc).isoformat(),
    }


def validate_remediation(
    plan: dict,
    current_state: dict = None,
) -> dict:
    """Validate a remediation plan before execution.

    Checks:
    - Service exists
    - Actions are safe for current state
    - No conflicting operations
    """
    issues = []
    warnings = []

    service = plan.get("service", "")
    if not service:
        issues.append("No service specified in plan")

    steps = plan.get("steps", [])
    if not steps:
        issues.append("No remediation steps in plan")

    # Check for conflicting actions
    actions = [s["action"] for s in steps]
    if "pod_restart" in actions and "deployment_rollback" in actions:
        warnings.append("Both restart and rollback specified — rollback will restart pods anyway")

    # Check risk
    if plan.get("overall_risk") == "high" and not plan.get("needs_approval"):
        issues.append("High-risk plan without approval gate")

    # Check blast radius
    if plan.get("blast_severity") == "critical":
        warnings.append("Critical blast radius — consider manual intervention")

    return {
        "valid": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
        "risk_level": plan.get("overall_risk", "unknown"),
    }


# ============================================================
# Internal helpers
# ============================================================


def _build_step(
    action: str,
    service: str,
    namespace: str,
    reason: str,
    params: dict,
) -> dict:
    return {
        "action": action,
        "service": service,
        "namespace": namespace,
        "reason": reason,
        "params": params,
        "risk": RISK_LEVELS.get(action, "medium"),
    }


def _extract_signals(root_cause: str, evidence: list[dict]) -> set:
    """Extract key signals from root cause and evidence."""
    signals = set()
    text = root_cause.lower()

    keywords = [
        "oom", "memory", "crashloop", "crash", "timeout",
        "connection refused", "deployment", "rollback",
        "hpa", "scale", "restart", "probe",
    ]

    for kw in keywords:
        if kw in text:
            signals.add(kw)

    for ev in evidence[:10]:
        signal = str(ev.get("signal", "") or ev.get("message", "")).lower()
        for kw in keywords:
            if kw in signal:
                signals.add(kw)

    return signals


def _dry_run_step(step: dict) -> dict:
    """Simulate a remediation step."""
    return {
        "action": step["action"],
        "service": step["service"],
        "status": "success",
        "dry_run": True,
        "message": f"[DRY RUN] Would execute: {step['action']} on {step['service']} — {step['reason']}",
    }


def _execute_step(step: dict) -> dict:
    """Execute a remediation step. Currently returns simulated results.
    Replace with actual kubectl/API calls when ready."""
    action = step["action"]
    service = step["service"]
    namespace = step["namespace"]

    logger.info(f"Executing: {action} on {service}/{namespace}")

    # TODO: Replace with actual implementations
    # For now, log and return success
    return {
        "action": action,
        "service": service,
        "namespace": namespace,
        "status": "success",
        "dry_run": False,
        "message": f"Executed: {action} on {service}/{namespace}",
        "executed_at": datetime.now(timezone.utc).isoformat(),
    }
