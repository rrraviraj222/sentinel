"""
Remediation Recommender
========================
Builds structured, safe remediation recommendations from RCA evidence.

Recommendation != Execution.
This module ADVISES only. It never modifies infrastructure.

Input:
    root_service          str
    root_cause            str
    ranked_evidence       list[dict]
    service_profile       dict | None   (ServiceProfile.to_dict())
    known_failure_pattern dict | None   (PatternMatch from failure_patterns.py)
    runbook               dict | None   (from runbook_generator.py)
    blast_radius          dict | None   (from blast_radius/detector.py)
    confidence_result     dict | None   (from confidence_engine.py)

Output:
{
    "recommended_actions":    list[dict],   # ordered by priority
    "safe_to_auto_execute":   bool,         # always False for write actions
    "requires_human_approval": bool,
    "risk_level":             str,          # "low" | "medium" | "high"
    "rollback_plan":          str,
    "verification_steps":     list[str],
    "owner_team":             str,
    "escalation_note":        str,
    "rca_summary":            str,          # one-sentence summary for the RCA
}

Each recommended_action:
{
    "priority":           str,   # "immediate" | "short_term" | "long_term"
    "action":             str,
    "rationale":          str,
    "category":           str,   # READ_ONLY | WRITE_SAFE | WRITE_RISKY | ESCALATE
    "risk_level":         str,
    "requires_approval":  bool,
}

Priority ordering:
  1. immediate  — stop the bleeding (read-only checks + safe rollback)
  2. short_term — fix the root cause (with approval)
  3. long_term  — prevent recurrence (process/config improvements)
"""
from __future__ import annotations

from src.agents.remediation.safety_checker import (
    check_safety, is_safe_to_auto_execute, overall_risk_level,
)

# ── Signal → action templates ─────────────────────────────────────────────────

_IMMEDIATE_TEMPLATES: dict[str, list[str]] = {
    "oom": [
        "Check current memory usage: kubectl top pods -n {ns} -l app={svc}",
        "Review OOM events: kubectl get events -n {ns} --field-selector involvedObject.name={svc}",
        "Fetch previous crash logs: kubectl logs -n {ns} -l app={svc} --previous",
    ],
    "restart": [
        "Check pod status: kubectl get pods -n {ns} -l app={svc} -o wide",
        "Fetch crash logs: kubectl logs -n {ns} -l app={svc} --previous",
        "Describe pod: kubectl describe pod -n {ns} -l app={svc}",
    ],
    "deployment": [
        "Identify recent deployment: kubectl rollout history deployment/{svc} -n {ns}",
        "Check pod status after rollout: kubectl get pods -n {ns} -l app={svc} -o wide",
        "Review GCP error spike: gcloud logging read 'resource.labels.container_name=\"{svc}\" AND severity>=ERROR' --limit=50",
    ],
    "config": [
        "Review recent ConfigMap changes: kubectl get configmap -n {ns} -l app={svc} -o yaml",
        "Check pod environment: kubectl describe pod -n {ns} -l app={svc}",
    ],
    "latency": [
        "Check pod resource pressure: kubectl top pods -n {ns} -l app={svc}",
        "Review GCP trace for slow hops: gcloud logging read 'resource.labels.container_name=\"{svc}\"' --limit=50",
        "Check upstream dependencies: kubectl get pods -n {ns} -o wide",
    ],
    "dependency": [
        "Check upstream service health: kubectl get pods -n {ns} -o wide",
        "Review dependency error logs: gcloud logging read 'severity>=ERROR' --limit=50",
    ],
}

_SHORT_TERM_TEMPLATES: dict[str, list[str]] = {
    "oom": [
        "[WRITE — requires approval] Increase memory limit: kubectl set resources deployment/{svc} -n {ns} --limits=memory=<new_limit>",
        "Profile memory usage to identify leak before increasing limits",
    ],
    "restart": [
        "[WRITE — requires approval] Restart deployment if pods are stuck: kubectl rollout restart deployment/{svc} -n {ns}",
        "Fix the underlying crash cause identified in logs",
    ],
    "deployment": [
        "[WRITE — requires approval] Roll back deployment: kubectl rollout undo deployment/{svc} -n {ns}",
        "Review MR diff for breaking changes before re-deploying",
    ],
    "config": [
        "[WRITE — requires approval] Revert ConfigMap to previous version",
        "Validate config changes in staging before re-applying",
    ],
    "latency": [
        "Add circuit breaker for upstream dependencies",
        "[WRITE — requires approval] Scale up replicas if CPU-bound: kubectl scale deployment/{svc} -n {ns} --replicas=<n>",
    ],
    "dependency": [
        "Check and restart failing upstream service",
        "Add retry with exponential backoff for dependency calls",
    ],
}

_LONG_TERM_TEMPLATES: dict[str, list[str]] = {
    "oom": [
        "Set up memory usage alerting at 80% of limit",
        "Add memory profiling to CI pipeline",
        "Review and tune JVM/heap settings if applicable",
    ],
    "restart": [
        "Add liveness probe tuning to prevent premature restarts",
        "Set up crash loop alerting",
    ],
    "deployment": [
        "Implement canary deployment to catch regressions early",
        "Add automated rollback trigger on error rate spike",
    ],
    "config": [
        "Add config validation step to CI/CD pipeline",
        "Use GitOps for config change tracking",
    ],
    "latency": [
        "Set up p99 latency SLO alerting",
        "Implement adaptive timeout based on upstream p99",
    ],
    "dependency": [
        "Add dependency health check to readiness probe",
        "Implement circuit breaker pattern for all upstream calls",
    ],
}

_VERIFICATION_TEMPLATES: dict[str, list[str]] = {
    "oom": [
        "Confirm memory usage is below limit: kubectl top pods -n {ns} -l app={svc}",
        "Monitor for 10 minutes — no new OOM events",
        "Verify pods are Running: kubectl get pods -n {ns} -l app={svc}",
    ],
    "restart": [
        "Confirm pods are Running: kubectl get pods -n {ns} -l app={svc}",
        "Verify no new crash events: kubectl get events -n {ns}",
    ],
    "deployment": [
        "Confirm rollout is stable: kubectl rollout status deployment/{svc} -n {ns}",
        "Verify error rate dropped in GCP logs",
    ],
    "latency": [
        "Verify p99 latency returned to baseline",
        "Check pod CPU is not throttled: kubectl top pods -n {ns} -l app={svc}",
    ],
}

_ROLLBACK_TEMPLATES: dict[str, str] = {
    "oom":        "[WRITE — requires approval] kubectl set resources deployment/{svc} -n {ns} --limits=memory=<previous_limit>",
    "restart":    "[WRITE — requires approval] kubectl rollout undo deployment/{svc} -n {ns}",
    "deployment": "[WRITE — requires approval] kubectl rollout undo deployment/{svc} -n {ns}",
    "config":     "[WRITE — requires approval] Revert ConfigMap for {svc} to previous version",
    "latency":    "[WRITE — requires approval] kubectl rollout undo deployment/{svc} -n {ns}",
    "dependency": "Restart the failing upstream service after confirming root cause",
}


# ── Public API ────────────────────────────────────────────────────────────────

def recommend(
    root_service: str,
    root_cause: str,
    ranked_evidence: list[dict] | None = None,
    service_profile: dict | None = None,
    known_failure_pattern: dict | None = None,
    runbook: dict | None = None,
    blast_radius: dict | None = None,
    confidence_result: dict | None = None,
    namespace: str = "production",
) -> dict:
    """
    Build structured remediation recommendations.

    Returns a RemediationResult dict.
    """
    svc       = root_service or "unknown-service"
    ns        = namespace or "production"
    evidence  = ranked_evidence or []
    rb        = runbook or {}
    br        = blast_radius or {}
    conf      = confidence_result or {}

    confidence        = conf.get("level") or "low"
    br_severity       = br.get("severity") or "low"
    pattern_name      = (known_failure_pattern or {}).get("pattern_name") or ""
    owner_team        = rb.get("owner_team") or _infer_owner(svc, service_profile)

    # Detect primary signal
    primary_signal = _detect_primary_signal(evidence, root_cause, pattern_name)

    # Build action lists
    immediate_raw  = _build_actions(primary_signal, svc, ns, "immediate")
    short_term_raw = _build_actions(primary_signal, svc, ns, "short_term")
    long_term_raw  = _build_actions(primary_signal, svc, ns, "long_term")
    verify_raw     = _build_verification(primary_signal, svc, ns)
    rollback_raw   = _build_rollback(primary_signal, svc, ns)

    # Enrich from runbook if available
    if rb.get("immediate_actions"):
        for action in rb["immediate_actions"][:2]:
            if action not in immediate_raw:
                immediate_raw.append(action)

    # Safety-check all actions
    all_actions_raw = immediate_raw + short_term_raw + long_term_raw
    safety_map = {
        s["action"]: s
        for s in check_safety(all_actions_raw, br_severity, confidence)
    }

    # Build recommended_actions with safety metadata
    recommended: list[dict] = []
    for priority, actions in [
        ("immediate",  immediate_raw[:3]),
        ("short_term", short_term_raw[:2]),
        ("long_term",  long_term_raw[:2]),
    ]:
        for action in actions:
            safety = safety_map.get(action, {})
            recommended.append({
                "priority":          priority,
                "action":            action,
                "rationale":         _build_rationale(action, primary_signal, root_cause),
                "category":          safety.get("category") or "READ_ONLY",
                "risk_level":        safety.get("risk_level") or "low",
                "requires_approval": safety.get("requires_approval") or False,
            })

    # Overall risk and approval
    all_safeties = list(safety_map.values())
    risk_level = overall_risk_level(all_safeties, br_severity)
    requires_approval = any(s.get("requires_approval") for s in all_safeties)
    safe_to_auto = is_safe_to_auto_execute(all_actions_raw)

    # Escalation note
    escalation_note = _build_escalation_note(
        confidence, br_severity, rb.get("escalation_needed", False),
        rb.get("escalation_reason", ""), owner_team
    )

    # RCA summary
    rca_summary = _build_rca_summary(
        svc, root_cause, primary_signal, confidence, br_severity, owner_team
    )

    return {
        "recommended_actions":     recommended,
        "safe_to_auto_execute":    safe_to_auto,
        "requires_human_approval": requires_approval,
        "risk_level":              risk_level,
        "rollback_plan":           rollback_raw,
        "verification_steps":      verify_raw,
        "owner_team":              owner_team,
        "escalation_note":         escalation_note,
        "rca_summary":             rca_summary,
    }


# ── Action builders ───────────────────────────────────────────────────────────

def _build_actions(signal: str, svc: str, ns: str, priority: str) -> list[str]:
    templates_map = {
        "immediate":  _IMMEDIATE_TEMPLATES,
        "short_term": _SHORT_TERM_TEMPLATES,
        "long_term":  _LONG_TERM_TEMPLATES,
    }
    templates = templates_map.get(priority, {})
    raw = templates.get(signal) or templates.get("restart") or []
    return [t.format(svc=svc, ns=ns) for t in raw]


def _build_verification(signal: str, svc: str, ns: str) -> list[str]:
    raw = _VERIFICATION_TEMPLATES.get(signal) or _VERIFICATION_TEMPLATES.get("restart") or []
    return [t.format(svc=svc, ns=ns) for t in raw]


def _build_rollback(signal: str, svc: str, ns: str) -> str:
    template = _ROLLBACK_TEMPLATES.get(signal) or _ROLLBACK_TEMPLATES.get("restart") or ""
    return template.format(svc=svc, ns=ns)


# ── Signal detection ──────────────────────────────────────────────────────────

def _detect_primary_signal(
    evidence: list[dict],
    root_cause: str,
    pattern_name: str,
) -> str:
    """Detect the primary signal type to drive recommendation templates."""
    # From failure pattern
    _PATTERN_TO_SIGNAL = {
        "oom_memory_leak":    "oom",
        "deployment_rollback": "deployment",
        "consumer_disconnect": "dependency",
        "cascade_failure":    "dependency",
        "config_drift":       "config",
        "db_connection_pool": "dependency",
        "cert_expiry":        "dependency",
        "resource_starvation": "latency",
    }
    if pattern_name in _PATTERN_TO_SIGNAL:
        return _PATTERN_TO_SIGNAL[pattern_name]

    # From evidence signals
    signal_counts: dict[str, int] = {}
    for ev in evidence:
        sig = (ev.get("signal_type") or ev.get("signal") or "").lower()
        if sig and sig not in ("unknown", ""):
            signal_counts[sig] = signal_counts.get(sig, 0) + 1

    if signal_counts:
        # Priority order: oom > restart > deployment > config > latency > dependency
        for sig in ("oom", "restart", "deployment", "config", "latency", "dependency"):
            if sig in signal_counts:
                return sig
        return max(signal_counts, key=signal_counts.get)

    # From root cause text
    rc_lower = (root_cause or "").lower()
    if any(k in rc_lower for k in ("oom", "memory", "killed", "exit code 137")):
        return "oom"
    if any(k in rc_lower for k in ("deploy", "rollout", "config change")):
        return "deployment"
    if any(k in rc_lower for k in ("restart", "crash", "crashloop")):
        return "restart"
    if any(k in rc_lower for k in ("latency", "slow", "timeout")):
        return "latency"
    if any(k in rc_lower for k in ("dependency", "upstream", "connection")):
        return "dependency"

    return "restart"  # safe default


# ── Helpers ───────────────────────────────────────────────────────────────────

def _infer_owner(svc: str, service_profile: dict | None) -> str:
    if service_profile:
        owners = service_profile.get("owners") or []
        if owners:
            return owners[0]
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


def _build_rationale(action: str, signal: str, root_cause: str) -> str:
    if "memory" in action.lower() or "oom" in action.lower():
        return f"OOM signal detected — memory investigation required"
    if "rollout" in action.lower() or "rollback" in action.lower():
        return f"Deployment signal detected — rollback may restore service"
    if "logs" in action.lower():
        return f"Collect evidence to confirm root cause: {root_cause[:80]}"
    if "verify" in action.lower() or "confirm" in action.lower():
        return "Verify service health after applying fix"
    return f"Recommended for {signal} signal in {root_cause[:60]}" if root_cause else f"Standard {signal} remediation step"


def _build_escalation_note(
    confidence: str,
    br_severity: str,
    escalation_needed: bool,
    escalation_reason: str,
    owner_team: str,
) -> str:
    if not escalation_needed and confidence == "high" and br_severity not in ("high", "critical"):
        return ""

    parts: list[str] = []
    if escalation_needed:
        parts.append(escalation_reason or "Escalation recommended")
    if br_severity in ("high", "critical"):
        parts.append(f"Blast radius is {br_severity} — notify {owner_team or 'on-call team'}")
    if confidence != "high":
        parts.append(f"Confidence is {confidence} — human review required before applying fixes")

    return ". ".join(parts) + "." if parts else ""


def _build_rca_summary(
    svc: str,
    root_cause: str,
    signal: str,
    confidence: str,
    br_severity: str,
    owner_team: str,
) -> str:
    parts = [f"Root cause: {svc} [{signal.upper()}]"]
    if root_cause:
        parts.append(root_cause[:120])
    parts.append(f"Confidence: {confidence}")
    if br_severity not in ("low",):
        parts.append(f"Blast radius: {br_severity}")
    if owner_team:
        parts.append(f"Owner: {owner_team}")
    return ". ".join(parts) + "."
