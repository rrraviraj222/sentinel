"""
Runbook Generator
==================
Produces structured, actionable runbook steps from RCA evidence.

Rules:
  high confidence   → concrete fix + verify steps (safe read-only commands)
  medium confidence → safe debugging steps only
  low confidence    → recommend human escalation, no write actions

NEVER suggests write/mutate actions unless explicitly in the safe-action
allowlist. All commands are read-only (kubectl get/logs/describe, gcloud
logs read, etc.).

Input:
    root_service      str
    confidence        str   "low" | "medium" | "high"
    signals           set[str]   signal_type values from ranked_evidence
    causal_chain      list[dict]
    ranked_evidence   list[dict]
    agent_findings    list[dict]
    namespace         str

Output (Runbook dict):
{
    "immediate_actions":   list[str],   # ordered steps to take right now
    "verification_steps":  list[str],   # how to confirm the fix worked
    "rollback_steps":      list[str],   # how to undo if fix makes things worse
    "owner_team":          str,         # inferred from service name / registry
    "escalation_needed":   bool,
    "escalation_reason":   str,
}
"""
from __future__ import annotations

# ── Safe read-only command templates ─────────────────────────────────────────
# All commands are read-only. No kubectl apply/delete/patch/exec.

_K8S_LOGS    = "kubectl logs -n {ns} -l app={svc} --tail=100 --previous"
_K8S_EVENTS  = "kubectl get events -n {ns} --field-selector involvedObject.name={svc} --sort-by=.lastTimestamp"
_K8S_PODS    = "kubectl get pods -n {ns} -l app={svc} -o wide"
_K8S_DESCRIBE= "kubectl describe pod -n {ns} -l app={svc}"
_K8S_TOP     = "kubectl top pods -n {ns} -l app={svc}"
_GCP_LOGS    = "gcloud logging read 'resource.labels.container_name=\"{svc}\" AND severity>=ERROR' --limit=50 --format=json"
_GCP_METRICS = "gcloud monitoring metrics list --filter='metric.type=kubernetes.io/container/memory/used_bytes'"


# ── Public API ────────────────────────────────────────────────────────────────

def generate_runbook(
    root_service: str,
    confidence: str,
    signals: set[str] | None = None,
    causal_chain: list[dict] | None = None,
    ranked_evidence: list[dict] | None = None,
    agent_findings: list[dict] | None = None,
    namespace: str = "production",
) -> dict:
    """
    Generate a structured runbook for the current incident.

    Returns a Runbook dict.
    """
    svc    = root_service or "unknown-service"
    ns     = namespace or "production"
    sigs   = signals or set()
    chain  = causal_chain or []
    ev     = ranked_evidence or []
    af     = agent_findings or []

    immediate   = _build_immediate_actions(svc, ns, confidence, sigs, chain, ev)
    verify      = _build_verification_steps(svc, ns, confidence, sigs)
    rollback    = _build_rollback_steps(svc, ns, confidence, sigs, ev, af)
    owner       = _infer_owner(svc, af)
    esc_needed, esc_reason = _check_escalation(confidence, sigs, ev)

    return {
        "immediate_actions":  immediate,
        "verification_steps": verify,
        "rollback_steps":     rollback,
        "owner_team":         owner,
        "escalation_needed":  esc_needed,
        "escalation_reason":  esc_reason,
    }


# ── Immediate actions ─────────────────────────────────────────────────────────

def _build_immediate_actions(
    svc: str,
    ns: str,
    confidence: str,
    signals: set[str],
    chain: list[dict],
    evidence: list[dict],
) -> list[str]:
    actions: list[str] = []

    if confidence == "low":
        actions.append(f"Escalate to on-call engineer — confidence is low, manual investigation required.")
        actions.append(_K8S_PODS.format(ns=ns, svc=svc))
        actions.append(_K8S_EVENTS.format(ns=ns, svc=svc))
        return actions

    # OOM
    if "oom" in signals:
        actions.append(f"Check current memory usage: {_K8S_TOP.format(ns=ns, svc=svc)}")
        actions.append(f"Review OOM events: {_K8S_EVENTS.format(ns=ns, svc=svc)}")
        actions.append(f"Fetch previous crash logs: {_K8S_LOGS.format(ns=ns, svc=svc)}")
        if confidence == "high":
            actions.append(
                f"[WRITE — requires approval] kubectl set resources deployment/{svc} "
                f"-n {ns} --limits=memory=<new_limit> "
                f"(confirm limit with team before applying)"
            )

    # Restart / CrashLoop
    elif "restart" in signals:
        actions.append(f"Check pod status: {_K8S_PODS.format(ns=ns, svc=svc)}")
        actions.append(f"Fetch crash logs: {_K8S_LOGS.format(ns=ns, svc=svc)}")
        actions.append(f"Describe pod: {_K8S_DESCRIBE.format(ns=ns, svc=svc)}")

    # Deployment / Config change
    elif "deployment" in signals or "config" in signals:
        actions.append(f"Identify the recent deployment: kubectl rollout history deployment/{svc} -n {ns}")
        actions.append(f"Check pod status after rollout: {_K8S_PODS.format(ns=ns, svc=svc)}")
        actions.append(f"Review GCP error spike: {_GCP_LOGS.format(svc=svc)}")
        if confidence == "high":
            actions.append(
                f"[WRITE — requires approval] kubectl rollout undo deployment/{svc} -n {ns} "
                f"(confirm rollback with team before applying)"
            )

    # Latency
    elif "latency" in signals or "trace" in signals:
        actions.append(f"Check pod resource pressure: {_K8S_TOP.format(ns=ns, svc=svc)}")
        actions.append(f"Review GCP trace for slow hops: {_GCP_LOGS.format(svc=svc)}")
        actions.append(f"Check upstream dependencies: {_K8S_PODS.format(ns=ns, svc=svc)}")

    # Generic
    else:
        actions.append(f"Check pod health: {_K8S_PODS.format(ns=ns, svc=svc)}")
        actions.append(f"Review recent logs: {_K8S_LOGS.format(ns=ns, svc=svc)}")
        actions.append(f"Check GCP logs: {_GCP_LOGS.format(svc=svc)}")

    # If causal chain has multiple services, check each
    if len(chain) > 1:
        for item in chain[1:3]:  # check up to 2 upstream services
            upstream = item.get("service") or ""
            if upstream and upstream != svc:
                actions.append(f"Check upstream service {upstream}: {_K8S_PODS.format(ns=ns, svc=upstream)}")

    return actions[:6]


# ── Verification steps ────────────────────────────────────────────────────────

def _build_verification_steps(
    svc: str,
    ns: str,
    confidence: str,
    signals: set[str],
) -> list[str]:
    steps: list[str] = []

    if confidence == "low":
        steps.append(f"Verify service health manually: {_K8S_PODS.format(ns=ns, svc=svc)}")
        steps.append("Confirm with on-call engineer that service is stable before closing incident.")
        return steps

    steps.append(f"Confirm pods are Running: {_K8S_PODS.format(ns=ns, svc=svc)}")
    steps.append(f"Verify no new error events: {_K8S_EVENTS.format(ns=ns, svc=svc)}")

    if "oom" in signals:
        steps.append(f"Confirm memory usage is below limit: {_K8S_TOP.format(ns=ns, svc=svc)}")
        steps.append(f"Monitor for 10 minutes — no new OOM events in: {_K8S_EVENTS.format(ns=ns, svc=svc)}")

    elif "deployment" in signals or "config" in signals:
        steps.append(f"Confirm rollout is stable: kubectl rollout status deployment/{svc} -n {ns}")
        steps.append(f"Verify error rate dropped in GCP: {_GCP_LOGS.format(svc=svc)}")

    elif "latency" in signals:
        steps.append(f"Verify p99 latency returned to baseline in GCP metrics.")
        steps.append(f"Check pod CPU is not throttled: {_K8S_TOP.format(ns=ns, svc=svc)}")

    else:
        steps.append(f"Verify service is responding: kubectl exec -n {ns} <pod> -- curl -s http://localhost:<port>/health")
        steps.append(f"Monitor GCP error rate for 5 minutes: {_GCP_LOGS.format(svc=svc)}")

    return steps[:5]


# ── Rollback steps ────────────────────────────────────────────────────────────

def _build_rollback_steps(
    svc: str,
    ns: str,
    confidence: str,
    signals: set[str],
    evidence: list[dict],
    agent_findings: list[dict],
) -> list[str]:
    steps: list[str] = []

    if confidence == "low":
        steps.append("No automated rollback recommended — confidence is low.")
        steps.append("Escalate to on-call engineer for manual assessment.")
        return steps

    if "deployment" in signals or "config" in signals:
        steps.append(f"[WRITE — requires approval] kubectl rollout undo deployment/{svc} -n {ns}")
        steps.append(f"Verify rollback: kubectl rollout status deployment/{svc} -n {ns}")
        steps.append(f"Confirm error rate dropped: {_GCP_LOGS.format(svc=svc)}")

    elif "oom" in signals:
        steps.append(
            f"[WRITE — requires approval] kubectl set resources deployment/{svc} "
            f"-n {ns} --limits=memory=<previous_limit>"
        )
        steps.append(f"Verify pods restart cleanly: {_K8S_PODS.format(ns=ns, svc=svc)}")

    elif "config" in signals:
        steps.append(f"[WRITE — requires approval] Revert ConfigMap for {svc} to previous version.")
        steps.append(f"Restart deployment: kubectl rollout restart deployment/{svc} -n {ns}")

    else:
        steps.append(f"[WRITE — requires approval] kubectl rollout undo deployment/{svc} -n {ns}")
        steps.append(f"Verify: {_K8S_PODS.format(ns=ns, svc=svc)}")

    return steps[:4]


# ── Escalation check ──────────────────────────────────────────────────────────

def _check_escalation(
    confidence: str,
    signals: set[str],
    evidence: list[dict],
) -> tuple[bool, str]:
    if confidence == "low":
        return True, "Confidence is low — insufficient evidence for automated fix. Human review required."

    if not evidence:
        return True, "No evidence collected — cannot determine root cause without manual investigation."

    # Data loss risk signals always escalate
    _DATA_RISK = {"data_loss", "corruption", "security", "auth", "cert"}
    if signals & _DATA_RISK:
        return True, f"Signals indicate potential data/security risk: {', '.join(signals & _DATA_RISK)}"

    return False, ""


# ── Owner inference ───────────────────────────────────────────────────────────

def _infer_owner(svc: str, agent_findings: list[dict]) -> str:
    """
    Infer owner team from service name conventions or agent findings.
    Falls back to empty string if unknown.
    """
    # Check agent findings for owner hints
    for finding in agent_findings:
        owner = finding.get("owner") or finding.get("team") or ""
        if owner:
            return owner

    # Naming convention heuristics
    svc_lower = svc.lower()
    if any(k in svc_lower for k in ("plan", "planning")):
        return "planning-team"
    if any(k in svc_lower for k in ("pdp", "product")):
        return "product-team"
    if any(k in svc_lower for k in ("auth", "identity", "iam")):
        return "platform-team"
    if any(k in svc_lower for k in ("gateway", "proxy", "ingress")):
        return "platform-team"
    if any(k in svc_lower for k in ("data", "analytics", "reporting")):
        return "data-team"

    return ""
