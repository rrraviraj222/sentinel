"""
Direct Answer Node
===================
Formats single-agent responses for direct domain queries.
Lightweight — no RCA formatting, no report generation.
Populates: direct_answer, direct_answer_sources, direct_escalation_required/reason.
Uses LLM for escalation detection.
"""

import json
from datetime import datetime, timezone

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("direct_answer", fallback={"direct_answer": "Unable to generate answer.", "final_markdown": ""})
def direct_answer_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {}) or {}
    service = parsed.get("service_name", "unknown")
    domain = state.get("target_domain", "unknown")
    investigation_mode = state.get("investigation_mode", "incident_rca")

    # Collect agent findings
    gcp = state.get("gcp_findings", {}) or {}
    k8s = state.get("k8s_findings", {}) or {}
    code = state.get("code_findings", {}) or {}
    knowledge = state.get("knowledge_findings", {}) or {}

    source, findings = _pick_source(domain, gcp, k8s, code, knowledge)

    # Extract answer content
    raw_summary = (
        findings.get("summary")
        or findings.get("issue")
        or findings.get("description")
        or findings.get("signal")
        or str(findings)[:300]
    )

    # For direct queries, synthesize a proper answer from findings if the summary is too generic
    summary = _synthesize_direct_answer(raw_summary, findings, source, state) if _is_generic_summary(raw_summary, findings) else raw_summary

    confidence = findings.get("confidence", "medium")
    severity = findings.get("severity", "info")

    # ── K8s degraded state detection ──
    if source == "k8s" and investigation_mode == "incident_rca":
        summary, severity, confidence = _adjust_k8s_status(summary, severity, confidence, findings, state)

    # Build source metadata
    sources = [{"domain": source, "confidence": confidence, "severity": severity}]

    # ── Escalation guard: only for incident_rca mode ──
    escalation_required = False
    escalation_reason = ""
    escalation_state = "NO_ESCALATION"
    observed_issues = []

    if investigation_mode in ("inventory", "metrics_query", "metrics_discovery"):
        # No escalation for observability/discovery flows
        # But note any issues observed for informational purposes
        _, _, observed_issues = _llm_assess_findings(findings, service)
        logger.info(f"[ESCALATION GUARD] mode={investigation_mode} — escalation suppressed, observed_issues={len(observed_issues)}")
    else:
        # Full escalation logic for incident_rca mode — single LLM call
        escalation_required, escalation_reason, observed_issues = _llm_assess_findings(findings, service)
        escalation_state = "AUTO_ESCALATED" if escalation_required else "NO_ESCALATION"

    # Format output
    markdown = _format_markdown(
        service=service,
        source=source,
        summary=summary,
        confidence=confidence,
        severity=severity,
        findings=findings,
        escalation_required=escalation_required,
        escalation_reason=escalation_reason,
        observed_issues=observed_issues,
    )

    logger.info(
        f"[DIRECT ANSWER] service={service} | domain={source} | "
        f"confidence={confidence} | severity={severity} | "
        f"escalation={escalation_required} | state={escalation_state} | "
        f"mode={investigation_mode}"
    )

    if escalation_required:
        logger.info(f"[ESCALATION_TRIGGER] state={escalation_state} reason={escalation_reason}")

    # Record escalation metric
    try:
        from src.observability.routing_metrics import record_routing_metric
        record_routing_metric({
            "query": state.get("direct_question", "")[:200],
            "route_selected": f"direct_{domain}",
            "target_domain": domain,
            "routing_mode": "direct",
            "escalated_to_investigate": escalation_required,
            "escalation_reason": escalation_reason,
            "confidence": confidence,
            "thread_id": state.get("investigation_id", ""),
            "investigation_mode": investigation_mode,
        })
    except Exception:
        pass

    return {
        "direct_answer": summary if isinstance(summary, str) else str(summary)[:500],
        "direct_answer_sources": sources,
        "direct_escalation_required": escalation_required,
        "direct_escalation_reason": escalation_reason or "",
        "direct_escalation_state": escalation_state,
        "final_answer": summary,
        "final_markdown": markdown,
        "confidence": confidence,
        "routing_mode": "direct",
        "force_escalation": escalation_required,
        "active_service": service,
        "active_namespace": state.get("resolved_namespace") or parsed.get("namespace", ""),
        "active_incident_id": state.get("investigation_id", ""),
        "active_time_range": {
            "incident_time": parsed.get("incident_time", ""),
            "time_range": parsed.get("time_range", ""),
        },
        "previous_route": "direct",
        "previous_domain": domain,
    }


def _llm_assess_findings(findings: dict, service: str) -> tuple[bool, str, list[str]]:
    """
    Single LLM call with Pydantic structured output.
    Returns (escalate, reason, observed_issues).
    """
    try:
        from src.core.llm import get_chat_llm, invoke_chain_with_retry
        from src.prompts.escalation_detection import ESCALATION_DETECTION_PROMPT, EscalationAssessment

        findings_text = _scope_findings_text(findings, service)
        llm = get_chat_llm().with_structured_output(EscalationAssessment)
        chain = ESCALATION_DETECTION_PROMPT | llm
        result: EscalationAssessment = invoke_chain_with_retry(chain, {"findings": findings_text})

        return result.escalate, result.reason, result.observed_issues

    except Exception as e:
        logger.warning(f"[ESCALATION] LLM assessment failed: {e}")
        return False, "", []


def _scope_findings_text(findings: dict, service: str) -> str:
    """Build findings text scoped to the target service only."""
    target = service.lower()
    signals = findings.get("signals") or findings.get("details") or []

    scoped = []
    for s in (signals if isinstance(signals, list) else []):
        if isinstance(s, dict):
            s_svc = (s.get("service") or "").lower()
            if not s_svc or s_svc == target or s.get("source") in ("pods", "metrics", "repo"):
                scoped.append(s)
        else:
            scoped.append(s)

    summary = findings.get("summary") or findings.get("issue") or ""
    result = {"service": service, "summary": summary, "severity": findings.get("severity", "info"), "signals": scoped}
    return json.dumps(result, default=str)[:3000]


def _pick_source(domain: str, gcp: dict, k8s: dict, code: dict, knowledge: dict) -> tuple[str, dict]:
    """Pick source by target domain first, then fallback to whichever has data."""
    domain_map = {"gcp": gcp, "k8s": k8s, "code": code, "knowledge": knowledge}
    if domain in domain_map and domain_map[domain]:
        return domain, domain_map[domain]
    if gcp:
        return "gcp", gcp
    if k8s:
        return "k8s", k8s
    if code:
        return "code", code
    if knowledge:
        return "knowledge", knowledge
    return "unknown", {}


def _is_generic_summary(summary: str, findings: dict) -> bool:
    """Summary is generic if evidence has significantly more content than the summary itself."""
    if not summary or len(summary) < 20:
        return True
    details = findings.get("evidence") or findings.get("details") or findings.get("signals") or []
    if not details:
        return False
    # If evidence descriptions collectively dwarf the summary, it's likely generic
    evidence_len = sum(
        len(d.get("description", "")) if isinstance(d, dict) else len(str(d))
        for d in (details[:5] if isinstance(details, list) else [details])
    )
    return evidence_len > len(summary) * 3


def _synthesize_direct_answer(raw_summary: str, findings: dict, source: str, state: dict) -> str:
    """Use LLM to synthesize a proper answer from findings for direct queries."""
    try:
        from src.core.llm import invoke_bedrock_raw

        details = findings.get("evidence") or findings.get("details") or findings.get("signals") or []
        if not details:
            return raw_summary

        # Build context from evidence descriptions
        evidence_text = "\n".join(
            f"- {d.get('description', str(d))[:400]}" if isinstance(d, dict) else f"- {str(d)[:400]}"
            for d in (details[:6] if isinstance(details, list) else [details])
        )

        question = state.get("direct_question", "") or state.get("raw_input", "")

        prompt = (
            f"User asked: {question}\n\n"
            f"Evidence collected:\n{evidence_text}\n\n"
            "Write a clear, informative answer that directly addresses the user's question "
            "using the evidence above. Do not restate the question. Be specific and technical. "
            "Use as much detail as the question warrants — short for simple status checks, "
            "longer with structure/code references for architecture or flow questions."
        )

        return invoke_bedrock_raw(prompt, max_tokens=1000)

    except Exception as e:
        logger.warning(f"[DIRECT ANSWER] synthesis failed: {e}")
        return raw_summary


def _adjust_k8s_status(
    summary: str, severity: str, confidence: str, findings: dict, state: dict
) -> tuple[str, str, str]:
    """
    Adjust K8s direct answer when pods are running but degradation signals exist.
    Prevents saying 'healthy' when restart/OOM evidence is present.
    Only considers signals for the TARGET service, not namespace-wide events.
    """
    raw_evidence = state.get("raw_k8s_evidence", {}) or {}
    restarts = raw_evidence.get("restarts", []) or []
    oom_signals = raw_evidence.get("oom_signals", []) or []

    # Get target service name to filter signals
    parsed = state.get("parsed_input", {}) or {}
    target_service = (parsed.get("service_name") or "").lower()

    # Only check pod-level signals that belong to the target service
    signals = findings.get("signals") or findings.get("details") or []
    service_signals_text = ""
    if isinstance(signals, list):
        for s in signals:
            s_str = json.dumps(s, default=str).lower() if isinstance(s, dict) else str(s).lower()
            # Only include if it mentions the target service or is a pod-level signal
            if target_service and target_service in s_str:
                service_signals_text += " " + s_str
            elif isinstance(s, dict) and s.get("source") == "pods":
                service_signals_text += " " + s_str

    # Check actual structured evidence (already service-scoped)
    has_restart = any(r > 0 for r in restarts if isinstance(r, (int, float)))
    has_oom = bool(oom_signals)

    # Only check service-specific text, not namespace-wide events
    has_crashloop = "crashloopbackoff" in service_signals_text
    has_restart = has_restart or "restart spike" in service_signals_text or "pod restarted" in service_signals_text
    has_oom = has_oom or "oomkill" in service_signals_text

    degradation_signals = []
    if has_oom:
        degradation_signals.append("OOMKilled")
    if has_crashloop:
        degradation_signals.append("CrashLoopBackOff")
    if has_restart:
        degradation_signals.append("pod restarts")

    if not degradation_signals:
        return summary, severity, confidence

    # Override healthy/info claims
    signals_str = ", ".join(degradation_signals)
    summary_lower = (summary or "").lower()

    if any(word in summary_lower for word in ("healthy", "no issues", "all pods are running", "looks good")):
        summary = (
            f"Pods are currently running, but recent degradation evidence was found: {signals_str}. "
            f"Status: degraded. Recommend monitoring or investigation."
        )

    # Upgrade severity from info to at least monitor/investigate
    if severity in ("info", "low"):
        severity = "medium" if not has_oom else "high"

    # Confidence should reflect uncertainty
    if confidence == "high":
        confidence = "medium"

    logger.info(f"[DIRECT_K8S_ADJUST] degraded status: {signals_str} | severity={severity}")

    return summary, severity, confidence



def _format_markdown(
    service: str,
    source: str,
    summary: str,
    confidence: str,
    severity: str,
    findings: dict,
    escalation_required: bool,
    escalation_reason: str,
    observed_issues: list[str] | None = None,
) -> str:
    source_labels = {
        "gcp": "GCP (Logs/Metrics/Traces)",
        "k8s": "Kubernetes",
        "code": "GitLab (Code/Deployments)",
        "knowledge": "Knowledge Graph",
    }

    lines = [
        f"## Direct Query \u2014 {service}",
        "",
        f"**Source:** {source_labels.get(source, source)}",
        f"**Confidence:** {confidence}",
        f"**Severity:** {severity}",
        "",
        "### Answer",
        "",
        summary if isinstance(summary, str) else str(summary)[:500],
    ]

    # Details
    details = findings.get("details") or findings.get("evidence") or findings.get("signals")
    if details:
        lines.append("")
        lines.append("### Details")
        lines.append("")
        if isinstance(details, list):
            for d in details[:5]:
                lines.append(f"- {d}" if isinstance(d, str) else f"- {json.dumps(d, default=str)[:300]}")
        elif isinstance(details, str):
            lines.append(details[:1000])
        else:
            lines.append(str(details)[:1000])

    # Observed issues note (metrics/discovery mode)
    if observed_issues:
        lines.append("")
        lines.append("> \u2139\ufe0f **Also observed:**")
        for issue in observed_issues:
            lines.append(f"> - {issue}")
        lines.append(">")
        lines.append("> Run a full investigation if you want RCA analysis.")

    # Escalation warning (incident_rca mode only)
    if escalation_required:
        lines.append("")
        lines.append(f"> \u26a0\ufe0f **Escalation triggered:** {escalation_reason}")
        lines.append("> Routing to full investigation pipeline.")
        if severity in ("medium", "high", "critical") and source == "k8s":
            lines.append(f"> Direct answer severity: {severity} — degradation signals detected.")

    lines.append("")
    lines.append(f"_Generated: {datetime.now(timezone.utc).strftime('%H:%M UTC')} | Mode: direct | Source: {source}_")

    return "\n".join(lines)
