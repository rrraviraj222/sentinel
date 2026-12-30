"""
Direct Answer Formatter
========================
Pure function. No LLM. No RCA generator.

Input:
    domain:   "k8s" | "gcp" | "code" | "knowledge"
    finding:  AgentFinding dict
    question: str  (original user query)
    service:  str

Output:
{
    "domain":        str,
    "service":       str,
    "answer":        str,   # plain-language answer
    "sections":      dict,  # domain-specific structured sections
    "confidence":    str,   # low | medium | high
    "called_agents": list[str],
    "markdown":      str,   # formatted markdown for UI
    "next_checks":   list[str],
}

Domain-specific section formats (from TODO spec):

K8S_ONLY:
    - current_state:  pod/deployment state
    - restarts_events: restarts and events
    - log_summary:    important logs summary
    - risk:           risk/issue
    - next_checks:    next checks

GCP_ONLY:
    - trace_log_metric: trace/log/metric summary
    - error_pattern:    error pattern
    - latency_status:   latency or status issue
    - affected_service: suspected affected service
    - next_checks:      next checks

CODE_ONLY:
    - recent_changes:   recent MR/deployment/config changes
    - risky_area:       risky code area
    - why_it_matters:   why it may matter
    - refs:             files/refs
    - next_checks:      next checks

KNOWLEDGE_ONLY:
    - topology_answer:  dependency map / architecture / runbook answer
    - related_services: related services
    - known_flow:       known flow
    - sources:          sources
    - next_checks:      next checks
"""
from __future__ import annotations

from datetime import datetime, timezone


def format_direct_answer(
    domain: str,
    finding: dict,
    question: str = "",
    service: str = "",
) -> dict:
    """
    Format an AgentFinding into a domain-specific direct answer.

    Returns the answer dict with markdown.
    """
    finding = finding or {}
    domain = domain.lower()

    issue = finding.get("issue") or ""
    confidence = finding.get("confidence") or "low"
    evidence = finding.get("evidence") or []
    limitations = finding.get("limitations") or []

    # Build domain-specific sections
    if domain == "k8s":
        sections = _k8s_sections(finding, evidence)
        answer = _k8s_answer(issue, sections)
    elif domain == "gcp":
        sections = _gcp_sections(finding, evidence)
        answer = _gcp_answer(issue, sections)
    elif domain == "code":
        sections = _code_sections(finding, evidence)
        answer = _code_answer(issue, sections)
    elif domain == "knowledge":
        sections = _knowledge_sections(finding, evidence)
        answer = _knowledge_answer(issue, sections)
    else:
        sections = {"issue": issue}
        answer = issue or "No findings available."

    next_checks = sections.get("next_checks") or _default_next_checks(domain, service)
    markdown = _render_markdown(domain, service, answer, sections, confidence, limitations, question)

    return {
        "domain":        domain,
        "service":       service,
        "answer":        answer,
        "sections":      sections,
        "confidence":    confidence,
        "called_agents": [domain],
        "markdown":      markdown,
        "next_checks":   next_checks,
    }


# ── K8S_ONLY ──────────────────────────────────────────────────────────────────

def _k8s_sections(finding: dict, evidence: list[dict]) -> dict:
    restarts = finding.get("metrics", {}).get("restart_count", 0)
    oom_items = [ev for ev in evidence if ev.get("signal_type") == "oom"]
    restart_items = [ev for ev in evidence if ev.get("signal_type") == "restart"]
    event_items = [ev for ev in evidence if ev.get("signal_type") in ("error_log", "unknown")]

    current_state = finding.get("issue") or "Pod state unknown"
    restarts_events = _summarize_evidence(restart_items + oom_items, max_items=3)
    log_summary = _summarize_evidence(event_items, max_items=3)
    risk = finding.get("suspected_root_cause") or _infer_k8s_risk(evidence)

    return {
        "current_state":   current_state,
        "restarts_events": restarts_events or f"Restart count: {restarts}",
        "log_summary":     log_summary or "No critical log signals found.",
        "risk":            risk or "No immediate risk detected.",
        "next_checks":     _k8s_next_checks(evidence, finding),
    }


def _k8s_answer(issue: str, sections: dict) -> str:
    parts = []
    if issue:
        parts.append(issue)
    if sections.get("risk") and sections["risk"] != "No immediate risk detected.":
        parts.append(f"Risk: {sections['risk']}")
    return " ".join(parts) if parts else "No K8s issues found."


def _infer_k8s_risk(evidence: list[dict]) -> str:
    for ev in evidence:
        sig = ev.get("signal_type") or ""
        if sig == "oom":
            return "OOMKilled — memory limit exceeded"
        if sig == "restart":
            return "Pod restart detected — check crash logs"
    return ""


def _k8s_next_checks(evidence: list[dict], finding: dict) -> list[str]:
    steps = []
    signals = {ev.get("signal_type") for ev in evidence}
    if "oom" in signals:
        steps.append("Check memory limits: `kubectl describe pod <pod> -n <namespace>`")
        steps.append("Review previous crash logs: `kubectl logs <pod> --previous`")
    if "restart" in signals:
        steps.append("Check pod events: `kubectl get events -n <namespace>`")
    if not steps:
        steps.append("Check pod status: `kubectl get pods -n <namespace>`")
        steps.append("Check recent events: `kubectl get events -n <namespace> --sort-by=.lastTimestamp`")
    return steps[:3]


# ── GCP_ONLY ──────────────────────────────────────────────────────────────────

def _gcp_sections(finding: dict, evidence: list[dict]) -> dict:
    trace_items = [ev for ev in evidence if ev.get("signal_type") == "trace"]
    error_items = [ev for ev in evidence if ev.get("signal_type") == "error_log"]
    latency_items = [ev for ev in evidence if ev.get("signal_type") == "latency"]

    metrics = finding.get("metrics") or {}

    return {
        "trace_log_metric": _summarize_evidence(trace_items + error_items[:2], max_items=3)
                            or finding.get("issue") or "No GCP signals found.",
        "error_pattern":    _summarize_evidence(error_items, max_items=3) or "No error pattern detected.",
        "latency_status":   _summarize_evidence(latency_items, max_items=2)
                            or _format_metrics(metrics),
        "affected_service": finding.get("called_service") or "",
        "next_checks":      _gcp_next_checks(evidence, finding),
    }


def _gcp_answer(issue: str, sections: dict) -> str:
    parts = []
    if issue:
        parts.append(issue)
    if sections.get("error_pattern") and sections["error_pattern"] != "No error pattern detected.":
        parts.append(sections["error_pattern"])
    return " ".join(parts) if parts else "No GCP issues found."


def _gcp_next_checks(evidence: list[dict], finding: dict) -> list[str]:
    steps = ["Check GCP Cloud Logging for ERROR severity in the incident window"]
    signals = {ev.get("signal_type") for ev in evidence}
    if "trace" in signals:
        steps.append("Inspect trace waterfall for latency hotspots")
    if "latency" in signals:
        steps.append("Check GMP metrics for CPU/memory spikes")
    return steps[:3]


def _format_metrics(metrics: dict) -> str:
    if not metrics:
        return "No metrics available."
    parts = []
    for k, v in list(metrics.items())[:3]:
        parts.append(f"{k}: {v}")
    return ", ".join(parts) if parts else "No metrics available."


# ── CODE_ONLY ─────────────────────────────────────────────────────────────────

def _code_sections(finding: dict, evidence: list[dict]) -> dict:
    deploy_items = [ev for ev in evidence if ev.get("signal_type") == "deployment"]
    config_items = [ev for ev in evidence if ev.get("signal_type") == "config"]
    metrics = finding.get("metrics") or {}

    recent_changes = _summarize_evidence(deploy_items + config_items, max_items=3) \
                     or finding.get("issue") or "No recent changes found."
    risky_area = finding.get("suspected_root_cause") or _infer_code_risk(evidence)
    refs = [ev.get("raw_ref") for ev in evidence if ev.get("raw_ref")]

    return {
        "recent_changes": recent_changes,
        "risky_area":     risky_area or "No risky area identified.",
        "why_it_matters": _code_why_it_matters(evidence),
        "refs":           refs[:5],
        "next_checks":    _code_next_checks(evidence, finding),
    }


def _code_answer(issue: str, sections: dict) -> str:
    parts = []
    if issue:
        parts.append(issue)
    if sections.get("risky_area") and sections["risky_area"] != "No risky area identified.":
        parts.append(f"Risk: {sections['risky_area']}")
    return " ".join(parts) if parts else "No code changes found."


def _infer_code_risk(evidence: list[dict]) -> str:
    for ev in evidence:
        summary = (ev.get("summary") or "").lower()
        if "memory" in summary or "limit" in summary:
            return "Memory limit or resource configuration change"
        if "timeout" in summary or "retry" in summary:
            return "Timeout or retry logic change"
        if "config" in summary or "env" in summary:
            return "Configuration or environment variable change"
    return ""


def _code_why_it_matters(evidence: list[dict]) -> str:
    for ev in evidence:
        summary = ev.get("summary") or ""
        if summary:
            return f"Recent change: {summary[:200]}"
    return "No direct correlation identified."


def _code_next_checks(evidence: list[dict], finding: dict) -> list[str]:
    steps = ["Review the MR diff for resource limit or config changes"]
    if finding.get("metrics", {}).get("mr_count", 0) > 0:
        steps.append("Check if deployment timing correlates with incident start time")
    steps.append("Run: git log --oneline -10 to see recent commits")
    return steps[:3]


# ── KNOWLEDGE_ONLY ────────────────────────────────────────────────────────────

def _knowledge_sections(finding: dict, evidence: list[dict]) -> dict:
    dep_items = [ev for ev in evidence if ev.get("signal_type") == "dependency"]
    other_items = [ev for ev in evidence if ev.get("signal_type") not in ("dependency",)]

    topology_answer = finding.get("issue") or _summarize_evidence(dep_items, max_items=3) or "No topology data available."
    related = list({ev.get("service") for ev in evidence if ev.get("service")})
    sources = list({ev.get("source") for ev in evidence if ev.get("source")})

    return {
        "topology_answer":  topology_answer,
        "related_services": related[:5],
        "known_flow":       _summarize_evidence(dep_items, max_items=3) or "No known flow data.",
        "sources":          sources[:3],
        "next_checks":      _knowledge_next_checks(evidence, finding),
    }


def _knowledge_answer(issue: str, sections: dict) -> str:
    parts = []
    if issue:
        parts.append(issue)
    if sections.get("topology_answer") and sections["topology_answer"] != issue:
        parts.append(sections["topology_answer"])
    return " ".join(parts) if parts else "No knowledge graph data found."


def _knowledge_next_checks(evidence: list[dict], finding: dict) -> list[str]:
    steps = ["Check the dependency map for upstream service health"]
    if finding.get("called_service"):
        steps.append(f"Investigate upstream service: {finding['called_service']}")
    steps.append("Review runbook for known failure patterns")
    return steps[:3]


# ── Shared helpers ────────────────────────────────────────────────────────────

def _summarize_evidence(items: list[dict], max_items: int = 3) -> str:
    if not items:
        return ""
    summaries = [
        (ev.get("summary") or ev.get("description") or "")[:120]
        for ev in items[:max_items]
        if ev.get("summary") or ev.get("description")
    ]
    return "; ".join(summaries) if summaries else ""


def _default_next_checks(domain: str, service: str) -> list[str]:
    defaults = {
        "k8s":       [f"kubectl get pods -n <namespace> -l app={service}"],
        "gcp":       ["Check GCP Cloud Logging for recent errors"],
        "code":      ["Review recent MRs in GitLab"],
        "knowledge": ["Check dependency map for upstream services"],
    }
    return defaults.get(domain, ["No next checks available."])


# ── Markdown renderer ─────────────────────────────────────────────────────────

_DOMAIN_LABELS = {
    "k8s":       "Kubernetes",
    "gcp":       "GCP (Logs/Metrics/Traces)",
    "code":      "GitLab (Code/Deployments)",
    "knowledge": "Knowledge Graph",
}

_SECTION_LABELS = {
    "k8s": {
        "current_state":   "Current State",
        "restarts_events": "Restarts & Events",
        "log_summary":     "Log Summary",
        "risk":            "Risk / Issue",
    },
    "gcp": {
        "trace_log_metric": "Trace / Log / Metric Summary",
        "error_pattern":    "Error Pattern",
        "latency_status":   "Latency / Status",
        "affected_service": "Suspected Affected Service",
    },
    "code": {
        "recent_changes": "Recent MR / Deployment / Config Changes",
        "risky_area":     "Risky Code Area",
        "why_it_matters": "Why It May Matter",
        "refs":           "Files / Refs",
    },
    "knowledge": {
        "topology_answer":  "Dependency / Architecture / Runbook",
        "related_services": "Related Services",
        "known_flow":       "Known Flow",
        "sources":          "Sources",
    },
}


def _render_markdown(
    domain: str,
    service: str,
    answer: str,
    sections: dict,
    confidence: str,
    limitations: list[str],
    question: str,
) -> str:
    label = _DOMAIN_LABELS.get(domain, domain.upper())
    lines = [
        f"## {label} — {service}",
        "",
        f"**Confidence:** {confidence}",
        "",
        "### Answer",
        "",
        answer,
    ]

    # Domain-specific sections
    section_labels = _SECTION_LABELS.get(domain, {})
    for key, heading in section_labels.items():
        value = sections.get(key)
        if not value:
            continue
        lines.append("")
        lines.append(f"### {heading}")
        lines.append("")
        if isinstance(value, list):
            for item in value:
                lines.append(f"- {item}")
        else:
            lines.append(str(value))

    # Next checks
    next_checks = sections.get("next_checks") or []
    if next_checks:
        lines.append("")
        lines.append("### Next Checks")
        lines.append("")
        for step in next_checks:
            lines.append(f"- {step}")

    # Limitations
    if limitations:
        lines.append("")
        lines.append("### Limitations")
        lines.append("")
        for lim in limitations[:3]:
            lines.append(f"- {lim}")

    lines.append("")
    lines.append(f"_Generated: {datetime.now(timezone.utc).strftime('%H:%M UTC')} | Mode: direct | Agent: {domain}_")

    return "\n".join(lines)
