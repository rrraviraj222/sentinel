"""
RCA Generator
==============
Builds a FinalRCA from structured evidence.
No raw logs. No hallucination. Evidence-only.

Input:
    reported_service        str
    root_service            str
    ranked_evidence         list[dict]
    timeline                list[dict]
    t0_candidate            dict
    causal_chain            list[dict]
    agent_findings          list[dict]
    budget_status           dict
    known_failure_match     dict | None
    similar_incidents       list[dict] | None
    namespace               str

Output:
    FinalRCA (as dict)
"""
from __future__ import annotations

from src.schemas.rca import FinalRCA
from src.intelligence.confidence.confidence_engine import calculate as _calc_confidence
from src.agents.runbook.runbook_generator import generate_runbook
from src.agents.runbook.handoff import build_handoff
from src.agents.remediation.recommender import recommend as _recommend

# Max evidence items in final RCA
_MAX_EVIDENCE = 10
# Max timeline items in final RCA
_MAX_TIMELINE = 10


def generate(
    reported_service: str,
    root_service: str,
    ranked_evidence: list[dict],
    timeline: list[dict],
    t0_candidate: dict,
    causal_chain: list[dict],
    agent_findings: list[dict],
    budget_status: dict,
    known_failure_match: dict | None = None,
    similar_incidents: list[dict] | None = None,
    namespace: str = "production",
    service_profile: dict | None = None,
    blast_radius: dict | None = None,
    failure_chain: dict | None = None,
) -> dict:
    """
    Build FinalRCA from structured evidence.
    Returns FinalRCA.model_dump() dict.
    """
    t0_candidate = t0_candidate or {}
    budget_status = budget_status or {}

    # Title
    title = _build_title(reported_service, root_service, t0_candidate)

    # What happened
    what_happened = _build_what_happened(
        reported_service, root_service, t0_candidate, causal_chain
    )

    # Why it happened
    why_it_happened = _build_why(root_service, ranked_evidence, t0_candidate, agent_findings)

    # Evidence (top N, no raw logs)
    evidence = _select_evidence(ranked_evidence, root_service)

    # Timeline (clean items only)
    clean_timeline = _clean_timeline(timeline)

    # Confidence (evidence-based engine)
    confidence_result = _calc_confidence(
        agent_findings=agent_findings,
        ranked_evidence=ranked_evidence,
        t0_candidate=t0_candidate,
        dependency_pivot_result={
            "root_service": root_service or reported_service or "",
            "causal_chain": causal_chain,
            "pivot_count": max(0, len(causal_chain) - 1) if causal_chain else 0,
            "confidence": "high" if (causal_chain and len(causal_chain) > 1) else "low",
        },
        known_failure_match=known_failure_match,
        budget_status=budget_status,
        root_service=root_service or reported_service or "",
    )
    confidence = confidence_result["level"]

    # Fixes
    short_term, long_term = _build_fixes(root_service, ranked_evidence, agent_findings)

    # Limitations
    limitations = _build_limitations(ranked_evidence, agent_findings, budget_status, failure_chain)

    # Next debug steps
    next_steps = _build_next_steps(root_service, ranked_evidence, limitations)

    # Runbook (Step 24)
    signals = {
        (ev.get("signal_type") or ev.get("signal") or "").lower()
        for ev in ranked_evidence
        if ev.get("signal_type") or ev.get("signal")
    } - {""}
    runbook = generate_runbook(
        root_service=root_service or reported_service or "",
        confidence=confidence,
        signals=signals,
        causal_chain=causal_chain,
        ranked_evidence=ranked_evidence,
        agent_findings=agent_findings,
        namespace=namespace,
    )

    # Handoff note (Step 24)
    handoff_note = build_handoff(
        confidence=confidence,
        escalation_needed=runbook.get("escalation_needed", False),
        escalation_reason=runbook.get("escalation_reason", ""),
        root_service=root_service or reported_service or "",
        root_cause=why_it_happened,
        limitations=limitations,
        similar_incidents=similar_incidents or [],
        runbook=runbook,
    )

    # Remediation recommendations (Step 30)
    remediation = _recommend(
        root_service=root_service or reported_service or "",
        root_cause=why_it_happened,
        ranked_evidence=ranked_evidence,
        service_profile=service_profile,
        known_failure_pattern=known_failure_match,
        runbook=runbook,
        blast_radius=blast_radius,
        confidence_result=confidence_result,
        namespace=namespace,
    )

    return FinalRCA(
        title=title,
        reported_service=reported_service or "",
        root_service=root_service or reported_service or "",
        what_happened=what_happened,
        why_it_happened=why_it_happened,
        evidence=evidence,
        timeline=clean_timeline,
        causal_chain=causal_chain or [],
        confidence=confidence,
        short_term_fix=short_term,
        long_term_fix=long_term,
        limitations=limitations,
        next_debug_steps=next_steps,
        immediate_actions=runbook.get("immediate_actions", []),
        verification_steps=runbook.get("verification_steps", []),
        rollback_steps=runbook.get("rollback_steps", []),
        handoff_note=handoff_note,
        remediation=remediation,
    ).model_dump()


# ── Builders ──────────────────────────────────────────────────────────────────

def _build_title(reported: str, root: str, t0: dict) -> str:
    signal = (t0.get("t0_signal") or "").upper()
    if root and root != reported and signal:
        return f"{root} {signal} causing {reported} failure"
    if root and signal:
        return f"{root} {signal}"
    if reported and signal:
        return f"{reported} {signal}"
    if reported:
        return f"{reported} incident"
    return "Incident investigation"


def _build_what_happened(
    reported: str,
    root: str,
    t0: dict,
    causal_chain: list[dict],
) -> str:
    ts = t0.get("t0_timestamp") or ""
    signal = (t0.get("t0_signal") or "").upper()
    ts_short = ts[11:19] if len(ts) >= 19 else ts  # HH:MM:SS

    if causal_chain and len(causal_chain) > 1:
        chain_parts = []
        for item in causal_chain:
            svc = item.get("service") or ""
            summary = item.get("summary") or ", ".join(item.get("signals") or [])
            chain_parts.append(f"{svc} ({summary[:60]})" if summary else svc)
        chain_str = " -> ".join(chain_parts)
        return (
            f"{reported} began failing. "
            f"Investigation traced the failure chain: {chain_str}. "
            f"Root cause identified as {root}."
        )

    if root and root != reported:
        return (
            f"{reported} experienced failures. "
            f"Root cause traced to {root}"
            + (f" [{signal}] at {ts_short}" if signal and ts_short else "")
            + "."
        )

    return (
        f"{reported} experienced failures"
        + (f" starting at {ts_short}" if ts_short else "")
        + (f" with signal [{signal}]" if signal else "")
        + "."
    )


def _build_why(
    root: str,
    ranked_evidence: list[dict],
    t0: dict,
    agent_findings: list[dict],
) -> str:
    t0_reason = t0.get("reason") or ""
    if t0_reason and len(t0_reason) > 20:
        return t0_reason[:500]

    root_ev = [
        ev for ev in ranked_evidence
        if ev.get("evidence_role") == "root_cause"
        or ev.get("service") == root
    ]
    if root_ev:
        top = root_ev[0]
        summary = top.get("summary") or top.get("description") or ""
        signal = (top.get("signal_type") or top.get("signal") or "").upper()
        svc = top.get("service") or root or ""
        if summary:
            return f"{svc} [{signal}]: {summary}"[:400]

    for finding in agent_findings:
        rc = finding.get("suspected_root_cause") or ""
        if rc and rc.lower() not in ("unknown", "none", ""):
            return rc[:400]

    return f"Root cause in {root}. Insufficient evidence to determine exact cause." if root else "Root cause undetermined."


def _select_evidence(ranked_evidence: list[dict], root_service: str) -> list[dict]:
    prioritized = sorted(
        [ev for ev in ranked_evidence if isinstance(ev, dict)],
        key=lambda ev: (
            0 if ev.get("evidence_role") == "root_cause" else
            1 if ev.get("service") == root_service else 2,
            -(ev.get("rank_score") or 0),
        ),
    )

    result = []
    for ev in prioritized[:_MAX_EVIDENCE]:
        result.append({
            "source":      ev.get("source") or ev.get("agent") or "",
            "service":     ev.get("service") or "",
            "signal_type": ev.get("signal_type") or ev.get("signal") or "",
            "severity":    ev.get("severity") or "info",
            "summary":     (ev.get("summary") or ev.get("description") or "")[:200],
            "timestamp":   ev.get("timestamp") or "",
            "confidence":  ev.get("confidence") or ev.get("rank_score") or 0.0,
            "role":        ev.get("evidence_role") or "",
        })
    return result


def _clean_timeline(timeline: list[dict]) -> list[dict]:
    result = []
    for item in (timeline or [])[:_MAX_TIMELINE]:
        if not isinstance(item, dict):
            continue
        event_text = (
            item.get("event")
            or item.get("message")
            or item.get("description")
            or item.get("summary")
            or item.get("reason")
            or ""
        )[:200]
        # If event text is just a raw timestamp, try alternative fields
        ts = item.get("timestamp") or ""
        if event_text and ts and ts in event_text and len(event_text) < len(ts) + 20:
            event_text = (
                item.get("issue")
                or item.get("signal_type")
                or item.get("source", "event")
            ) or "event"
        # Always include — use source as fallback label
        if not event_text:
            source = item.get("source") or "log"
            sev = item.get("severity") or "info"
            event_text = f"{source} {sev} event"
        result.append({
            "timestamp": ts,
            "service":   item.get("service") or "",
            "event":     event_text,
            "source":    item.get("source") or "",
            "severity":  item.get("severity") or "info",
        })
    return result


def _build_fixes(
    root: str,
    ranked_evidence: list[dict],
    agent_findings: list[dict],
) -> tuple[str, str]:
    root_signals = {
        (ev.get("signal_type") or ev.get("signal") or "").lower()
        for ev in ranked_evidence
        if ev.get("service") == root
    }

    short_term = ""
    long_term = ""

    if "oom" in root_signals:
        short_term = f"Restart {root} pods and increase memory limit temporarily."
        long_term = f"Profile {root} memory usage, fix memory leak, set appropriate resource limits."
    elif "restart" in root_signals:
        short_term = f"Check {root} pod logs for crash reason and restart if needed."
        long_term = f"Fix the underlying crash cause in {root} and add liveness probe tuning."
    elif "deployment" in root_signals or "config" in root_signals:
        short_term = f"Roll back the recent deployment or config change for {root}."
        long_term = f"Add canary deployment and config validation for {root}."
    elif "dependency" in root_signals or "latency" in root_signals:
        short_term = f"Check upstream dependencies of {root} and add circuit breaker."
        long_term = f"Implement retry with backoff and dependency health checks for {root}."
    else:
        short_term = f"Investigate {root} logs and restart if degraded."
        long_term = f"Add monitoring and alerting for {root} to detect issues earlier."

    for finding in agent_findings:
        for ev in (finding.get("evidence") or []):
            summary = (ev.get("summary") or "").lower()
            if "increase" in summary or "limit" in summary:
                long_term = summary[:200]
                break

    return short_term, long_term


def _build_limitations(
    ranked_evidence: list[dict],
    agent_findings: list[dict],
    budget_status: dict,
    failure_chain: dict | None = None,
) -> list[str]:
    limitations = []

    if budget_status.get("exhausted"):
        reason = budget_status.get("stop_reason") or "budget limit reached"
        limitations.append(f"Investigation stopped early: {reason}")

    # Chain gaps from failure intelligence — indicate incomplete causal reasoning
    chain_gaps = (failure_chain or {}).get("chain_gaps") or []
    for gap in chain_gaps:
        # Extract the human-readable part after the colon
        if ":" in gap:
            limitations.append(gap.split(":", 1)[1].strip())
        else:
            limitations.append(gap)

    agents_with_data = {ev.get("agent") or ev.get("source") for ev in ranked_evidence if ev.get("agent") or ev.get("source")}
    for agent in ("k8s", "gcp", "code", "knowledge"):
        if agent not in agents_with_data:
            limitations.append(f"No {agent} evidence collected")

    for finding in agent_findings:
        for lim in (finding.get("limitations") or []):
            if lim and lim not in limitations:
                limitations.append(lim)

    root_count = sum(1 for ev in ranked_evidence if ev.get("evidence_role") == "root_cause")
    if root_count == 0:
        limitations.append("No root-cause evidence found — RCA is based on symptom signals only")

    return limitations[:8]


def _build_next_steps(
    root: str,
    ranked_evidence: list[dict],
    limitations: list[str],
) -> list[str]:
    steps = []

    if any("root-cause evidence" in lim for lim in limitations):
        steps.append(f"Collect K8s pod logs and events for {root}")
        steps.append(f"Check GCP Cloud Logging for {root} errors in the incident window")

    if any("No k8s" in lim for lim in limitations):
        steps.append(f"Run: kubectl logs -n <namespace> -l app={root} --previous")
    if any("No gcp" in lim for lim in limitations):
        steps.append(f"Check GCP Cloud Logging for {root} with severity>=ERROR")
    if any("No code" in lim for lim in limitations):
        steps.append(f"Review recent MRs and deployments for {root}")

    if not steps:
        steps.append(f"Verify {root} is fully recovered and monitor for recurrence")
        steps.append("Add alerting for the detected signal type to catch future incidents earlier")

    return steps[:5]
