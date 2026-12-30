"""
Enterprise RCA Report Builder
===============================
Generates professional incident investigation reports.
Outputs both markdown (human-readable) and structured JSON (machine-readable).
No debug noise. No raw prints. Clean, executive-ready.
"""

from datetime import datetime, timezone

from src.common.logger import get_logger

logger = get_logger()

SEVERITY_BADGE = {"critical": "🔴 CRITICAL", "high": "🟠 HIGH", "medium": "🟡 MEDIUM", "low": "🟢 LOW", "unknown": "⚪ UNKNOWN"}
CONFIDENCE_BADGE = {"high": "✅ HIGH", "medium": "⚠️ MEDIUM", "low": "❌ LOW", "none": "❓ NONE"}
WEIGHTED_CONFIDENCE_BADGE = {
    "HIGH_CONFIDENCE": "✅ HIGH CONFIDENCE",
    "MEDIUM_CONFIDENCE": "⚠️ MEDIUM CONFIDENCE",
    "LOW_CONFIDENCE": "❌ LOW CONFIDENCE",
    "DEGRADED_OBSERVABILITY": "🔻 DEGRADED OBSERVABILITY",
}


def build_rca_report(state: dict) -> dict:
    """Build complete enterprise RCA report from investigation state.

    Returns:
        {"markdown": str, "json_report": dict}
    """
    try:
        # Contract: ensure rca_report has all required fields before rendering
        from src.contracts.rca_contract import repair_rca_report
        rca = state.get("rca_report", {}) or {}
        state["rca_report"] = repair_rca_report(rca, state)

        ctx = _extract_context(state)
        markdown = _render_markdown(ctx)
        json_report = _render_json(ctx)

        logger.info(f"RCA report generated: {len(markdown)} chars, service={ctx['service']}")

        return {"markdown": markdown, "json_report": json_report}

    except Exception as e:
        logger.warning(f"Report generation failed: {e}")
        return {
            "markdown": f"# RCA Report Generation Failed\n\nError: {e}\n",
            "json_report": {"error": str(e)},
        }


# ============================================================
# Context Extraction
# ============================================================


def _extract_context(state: dict) -> dict:
    """Extract all report-relevant data from state."""
    parsed = state.get("parsed_input", {}) or {}
    rca = state.get("rca_report", {}) or {}
    final_answer = state.get("final_answer", {}) or {}
    reason = final_answer.get("reason", {}) or {}

    return {
        "service": parsed.get("service_name", "unknown"),
        "namespace": (
            state.get("resolved_namespace")
            or state.get("active_namespace")
            or parsed.get("namespace")
            or "unknown"
        ),
        "severity": final_answer.get("severity") or rca.get("severity", "unknown"),
        "needs_escalation": final_answer.get("needs_escalation", False),
        "summary": reason.get("summary") or rca.get("summary", ""),
        "root_cause": (
            reason.get("probable_root_cause")
            or reason.get("root_cause")
            or rca.get("root_cause")
            or rca.get("probable_root_cause")  # key used by _to_legacy_rca_report
            or _derive_root_cause_from_failure_chain(state)
            or _derive_root_cause_from_scoring(state)
        ),
        "customer_impact": reason.get("customer_impact", ""),
        "confidence": state.get("confidence") or reason.get("confidence", "low"),
        "root_cause_confidence": state.get("root_cause_confidence", {}),
        "uncertainty_score": state.get("uncertainty_score", 1.0),
        "weighted_confidence_score": state.get("weighted_confidence_score", 0.0) or 0.0,
        "confidence_breakdown": state.get("confidence_breakdown", {}) or {},
        "confidence_label": (
            (state.get("rca_report") or {}).get("confidence_label", "")
            or _fallback_confidence_label(state)
        ),
        "timeline": state.get("incident_timeline", []) or [],
        "timeline_markdown": state.get("timeline_markdown", ""),
        "timeline_confidence": state.get("timeline_confidence", {}),
        "first_failure": state.get("first_failure_event", {}),
        "cascading_sequence": state.get("cascading_sequence", []),
        "escalation_points": state.get("escalation_points", []),
        "dep_graph": state.get("runtime_dependency_graph", {}),
        "trace_edges": state.get("runtime_trace_edges", []),
        "failure_propagation": state.get("failure_propagation", []),
        "blast_radius": state.get("blast_radius", {}),
        "blast_amplifiers": state.get("blast_amplifiers", []),
        "bottleneck_services": state.get("bottleneck_services", []),
        "critical_services": state.get("critical_services", []),
        "cascading_failure_paths": state.get("cascading_failure_paths", []),
        "recommendations": (
            state.get("ranked_recommendations", [])
            or reason.get("recommendations", [])
            or rca.get("recommendations", [])
        ),
        "historical_matches": state.get("historical_matches", []),
        "predicted_failures": state.get("predicted_failures", []),
        "reflection": state.get("reflection_feedback", {}),
        "rca_quality_score": state.get("rca_quality_score", 0),
        "probabilistic_scores": state.get("probabilistic_scores", []),
        "propagation_scores": state.get("propagation_scores", {}),
        "evidence_count": len(state.get("ranked_evidence", [])),
        "investigation_id": state.get("investigation_id", ""),
        "investigation_rounds": state.get("investigation_rounds", 1),
    }


# ============================================================
# Markdown Rendering
# ============================================================


def _render_markdown(ctx: dict) -> str:
    """Render full enterprise markdown report."""
    sections = []

    sections.append(_section_header(ctx))
    sections.append(_section_executive_summary(ctx))
    sections.append(_section_weighted_confidence(ctx))
    sections.append(_section_incident_overview(ctx))
    sections.append(_section_root_cause(ctx))
    sections.append(_section_timeline(ctx))
    sections.append(_section_dependency_analysis(ctx))
    sections.append(_section_failure_propagation(ctx))
    sections.append(_section_blast_radius(ctx))
    sections.append(_section_customer_impact(ctx))
    sections.append(_section_confidence(ctx))
    sections.append(_section_historical(ctx))
    sections.append(_section_recommendations(ctx))
    sections.append(_section_preventive_actions(ctx))
    sections.append(_section_predicted_risks(ctx))
    sections.append(_section_footer(ctx))

    return "\n\n".join(s for s in sections if s)


def _section_header(ctx: dict) -> str:
    sev = SEVERITY_BADGE.get(ctx["severity"], ctx["severity"])
    return (
        f"# Incident Report — {ctx['service']}\n\n"
        f"| Field | Value |\n"
        f"|-------|-------|\n"
        f"| Service | `{ctx['service']}` |\n"
        f"| Namespace | `{ctx['namespace']}` |\n"
        f"| Severity | {sev} |\n"
        f"| Investigation ID | `{ctx['investigation_id'][:12]}` |\n"
        f"| Rounds | {ctx['investigation_rounds']} |"
    )


def _section_executive_summary(ctx: dict) -> str:
    summary = ctx["summary"] or f"Investigation of {ctx['service']} incident."
    escalation = "\n\n> ⚠️ **ESCALATION REQUIRED** — This incident needs human review." if ctx["needs_escalation"] else ""

    lines = [f"## Executive Summary\n\n{summary}{escalation}\n"]

    # Weighted confidence panel
    weighted_score = ctx.get("weighted_confidence_score", 0.0)
    breakdown = ctx.get("confidence_breakdown", {})
    label = ctx.get("confidence_label", "")

    if weighted_score or breakdown:
        badge = WEIGHTED_CONFIDENCE_BADGE.get(label, label or "UNKNOWN")
        lines.append(f"\n**Observability Assessment:** {badge} (score: {weighted_score:.3f})\n")

        sources_present = breakdown.get("sources_present", [])
        sources_missing = breakdown.get("sources_missing", [])
        penalties = breakdown.get("penalties_applied", {})

        if sources_present:
            lines.append(f"- **Active telemetry:** {', '.join(sources_present)}")
        if sources_missing:
            lines.append(f"- **Missing telemetry:** {', '.join(sources_missing)}")
        if penalties:
            penalty_strs = [f"{k} ({v:+.3f})" for k, v in penalties.items()]
            lines.append(f"- **Penalties:** {', '.join(penalty_strs)}")

        # Top contributing sources
        contributions = breakdown.get("source_contributions", {})
        if contributions:
            top = sorted(contributions.items(), key=lambda x: x[1], reverse=True)[:3]
            top_strs = [f"{s} ({v:.3f})" for s, v in top if v > 0]
            if top_strs:
                lines.append(f"- **Top evidence sources:** {', '.join(top_strs)}")

        # Observability status
        if label == "DEGRADED_OBSERVABILITY":
            lines.append("\n> ⚠️ **Observability is degraded** — conclusions may be less reliable due to missing telemetry.")

    return "\n".join(lines)


def _section_weighted_confidence(ctx: dict) -> str:
    """Detailed weighted confidence explanation section."""
    breakdown = ctx.get("confidence_breakdown", {})
    if not breakdown:
        return ""

    weighted_score = ctx.get("weighted_confidence_score", 0.0)
    uncertainty = ctx.get("uncertainty_score", 1.0)
    contributions = breakdown.get("source_contributions", {})
    raw_score = breakdown.get("raw_weighted_score", 0.0)
    penalty_total = breakdown.get("penalty_total", 0.0)

    lines = ["## Evidence Confidence Breakdown\n"]
    lines.append("| Source | Weight | Contribution |")
    lines.append("|--------|--------|--------------|")

    from src.graph.intelligence.evidence_confidence import SOURCE_WEIGHTS
    for source in SOURCE_WEIGHTS:
        contrib = contributions.get(source, 0.0)
        status = "✅" if contrib > 0 else "❌"
        lines.append(f"| {status} {source} | {SOURCE_WEIGHTS[source]:.2f} | {contrib:.4f} |")

    lines.append(f"\n| Metric | Value |")
    lines.append(f"|--------|-------|")
    lines.append(f"| Raw weighted score | {raw_score:.4f} |")
    lines.append(f"| Penalty total | {penalty_total:+.4f} |")
    lines.append(f"| **Final confidence** | **{weighted_score:.4f}** |")
    lines.append(f"| Uncertainty | {uncertainty:.4f} |")

    return "\n".join(lines)


def _section_incident_overview(ctx: dict) -> str:
    first = ctx["first_failure"]
    if not first:
        return ""

    return (
        f"## Incident Overview\n\n"
        f"| Metric | Value |\n"
        f"|--------|-------|\n"
        f"| First Failure | `{first.get('service', '')}` at `{_fmt_time(first.get('timestamp', ''))}` |\n"
        f"| First Signal | {first.get('event', '')[:80]} |\n"
        f"| Cascade Depth | {len(ctx['cascading_sequence'])} events |\n"
        f"| Evidence Items | {ctx['evidence_count']} |\n"
        f"| Escalation Points | {len(ctx['escalation_points'])} |"
    )


def _section_root_cause(ctx: dict) -> str:
    rc = ctx["root_cause"]
    rc_conf = ctx["root_cause_confidence"]
    conf_label = CONFIDENCE_BADGE.get(rc_conf.get("label", "low"), "❓")

    lines = [f"## Root Cause\n\n{rc}\n"]

    if rc_conf.get("all_candidates"):
        lines.append("**Candidate Services:**\n")
        lines.append("| Service | Score |")
        lines.append("|---------|-------|")
        for c in rc_conf["all_candidates"][:5]:
            lines.append(f"| `{c['service']}` | {c['score']:.3f} |")

    lines.append(f"\n**Confidence:** {conf_label}")

    return "\n".join(lines)


def _section_timeline(ctx: dict) -> str:
    if ctx["timeline_markdown"]:
        return ctx["timeline_markdown"]

    if not ctx["timeline"]:
        return "## Timeline\n\n_No timeline data available._"

    lines = ["## Timeline\n"]
    lines.append("| # | Time | Event | Severity |")
    lines.append("|---|------|-------|----------|")

    for ev in ctx["timeline"][:15]:
        ts = _fmt_time(ev.get("timestamp", ""))
        event = ev.get("event", "")[:70]
        sev = ev.get("severity", "info")
        icon = {"critical": "🔴", "high": "🟠", "medium": "🟡"}.get(sev, "⚪")
        lines.append(f"| {ev.get('sequence', '')} | {ts} | {event} | {icon} {sev} |")

    return "\n".join(lines)


def _section_dependency_analysis(ctx: dict) -> str:
    dep_graph = ctx["dep_graph"]
    trace_edges = ctx["trace_edges"]
    bottlenecks = ctx["bottleneck_services"]
    critical = ctx["critical_services"]

    if not dep_graph and not trace_edges:
        return ""

    lines = ["## Runtime Dependency Analysis\n"]

    # Trace edges
    if trace_edges:
        lines.append("**Service Call Path (from traces):**\n")
        lines.append("```")
        for edge in trace_edges[:10]:
            error_flag = " ❌" if edge.get("has_errors") else ""
            latency = f" ({edge.get('latency_ms', 0):.0f}ms)" if edge.get("latency_ms") else ""
            lines.append(f"  {edge.get('source', '')} → {edge.get('target', '')}{latency}{error_flag}")
        lines.append("```\n")

    # Bottlenecks
    if bottlenecks:
        lines.append("**Bottleneck Services:**\n")
        lines.append("| Service | Reason | Severity |")
        lines.append("|---------|--------|----------|")
        for b in bottlenecks[:5]:
            lines.append(f"| `{b.get('service', '')}` | {b.get('reason', '')} | {b.get('severity', '')} |")
        lines.append("")

    # Critical services
    if critical:
        lines.append("**Critical Services (single points of failure):**\n")
        for c in critical[:5]:
            deps = ", ".join(c.get("dependents", [])[:4])
            lines.append(f"- `{c.get('service', '')}` — {c.get('reason', '')} (dependents: {deps})")

    return "\n".join(lines)


def _section_failure_propagation(ctx: dict) -> str:
    failures = ctx["failure_propagation"]
    cascading = ctx["cascading_failure_paths"]

    if not failures and not cascading:
        return ""

    lines = ["## Failure Propagation\n"]

    if failures:
        lines.append("**Failure Order (earliest first = likely root cause):**\n")
        lines.append("```")
        for i, f in enumerate(failures[:8], 1):
            lines.append(f"  {i}. {f.get('service', '')} [{f.get('status', '')}] at {_fmt_time(f.get('timestamp', ''))}")
        lines.append("```\n")

    if cascading:
        lines.append("**Cascading Failure Chains:**\n")
        for cascade in cascading[:3]:
            chain = " → ".join(cascade.get("chain", []))
            lines.append(f"- `{chain}` (depth: {cascade.get('depth', 0)})")

    return "\n".join(lines)


def _section_blast_radius(ctx: dict) -> str:
    blast = ctx["blast_radius"]
    amplifiers = ctx["blast_amplifiers"]

    if not blast:
        return ""

    lines = ["## Blast Radius\n"]

    if isinstance(blast, dict):
        sev = blast.get("severity", "unknown")
        lines.append(f"**Severity:** {SEVERITY_BADGE.get(sev, sev)}\n")

        impacted = blast.get("impacted_services", {})
        if isinstance(impacted, dict) and impacted:
            lines.append(f"**Impacted Services:** {len(impacted)}\n")
            lines.append("| Service | Depth | Impact Score |")
            lines.append("|---------|-------|--------------|")
            for svc, data in list(impacted.items())[:8]:
                if isinstance(data, dict):
                    lines.append(f"| `{svc}` | {data.get('depth', '')} | {data.get('impact_score', '')} |")
                else:
                    lines.append(f"| `{svc}` | — | — |")
    else:
        lines.append(str(blast)[:200])

    if amplifiers:
        lines.append("\n**Blast Amplifiers:**\n")
        for a in amplifiers[:3]:
            lines.append(
                f"- `{a.get('service', '')}` — fanout={a.get('fanout', 0)}, "
                f"amplification={a.get('amplification_factor', 0)}x"
            )

    return "\n".join(lines)


def _section_customer_impact(ctx: dict) -> str:
    impact = ctx["customer_impact"]
    if not impact:
        return ""

    return f"## Customer Impact\n\n{impact}"


def _section_confidence(ctx: dict) -> str:
    rc_conf = ctx["root_cause_confidence"]
    uncertainty = ctx["uncertainty_score"]
    timeline_conf = ctx["timeline_confidence"]
    quality = ctx["rca_quality_score"]

    lines = ["## Confidence & Uncertainty\n"]

    lines.append("| Metric | Value |")
    lines.append("|--------|-------|")
    lines.append(f"| Root Cause Confidence | {CONFIDENCE_BADGE.get(rc_conf.get('label', 'low'), '❓')} ({rc_conf.get('confidence', 0):.3f}) |")
    lines.append(f"| Uncertainty Score | {uncertainty:.3f} |")
    lines.append(f"| Timeline Confidence | {timeline_conf.get('label', 'unknown')} ({timeline_conf.get('confidence', 0):.3f}) |")
    lines.append(f"| RCA Quality Score | {quality}/10 |")

    if rc_conf.get("separation_from_second"):
        lines.append(f"| Separation from 2nd | {rc_conf['separation_from_second']:.3f} |")

    # Propagation scores
    prop = ctx["propagation_scores"]
    if prop:
        lines.append("\n**Failure Propagation Probability:**\n")
        for svc, data in list(prop.items())[:5]:
            if isinstance(data, dict):
                lines.append(f"- `{svc}`: {data.get('propagation_probability', 0):.3f} (downstreams: {data.get('downstream_count', 0)})")

    return "\n".join(lines)


def _section_historical(ctx: dict) -> str:
    matches = ctx["historical_matches"]
    if not matches:
        return ""

    lines = ["## Similar Historical Incidents\n"]

    for match in matches[:5]:
        record = match.get("record") or match.get("pattern", match)
        score = match.get("similarity_score", 0)
        svc = record.get("service", "")
        rc = record.get("root_cause") or record.get("root_cause_summary", "")
        resolution = record.get("resolution", "")

        lines.append(f"- **{svc}** (similarity: {score:.2f})")
        lines.append(f"  - Root cause: {rc[:100]}")
        if resolution:
            lines.append(f"  - Resolution: {resolution[:100]}")

    return "\n".join(lines)


def _section_recommendations(ctx: dict) -> str:
    recs = ctx["recommendations"]
    if not recs:
        return "## Recommendations\n\n_No recommendations generated._"

    lines = ["## Recommendations\n"]

    for i, rec in enumerate(recs[:8], 1):
        if isinstance(rec, dict):
            action = rec.get("action") or rec.get("description", "")
            priority = rec.get("priority", "medium")
            badge = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(priority, "⚪")
            lines.append(f"{i}. {badge} **[{priority.upper()}]** {action}")
        else:
            lines.append(f"{i}. {rec}")

    return "\n".join(lines)


def _section_preventive_actions(ctx: dict) -> str:
    """Generate preventive actions from reflection feedback and historical data."""
    reflection = ctx["reflection"]
    missing = reflection.get("missing_evidence", [])
    weak = reflection.get("weak_claims", [])

    if not missing and not weak:
        return ""

    lines = ["## Preventive Actions\n"]

    if missing:
        lines.append("**Investigation Gaps to Address:**\n")
        for m in missing[:5]:
            lines.append(f"- {m}")

    if weak:
        lines.append("\n**Areas Needing Stronger Evidence:**\n")
        for w in weak[:5]:
            lines.append(f"- {w}")

    return "\n".join(lines)


def _section_predicted_risks(ctx: dict) -> str:
    predictions = ctx["predicted_failures"]
    if not predictions:
        return ""

    lines = ["## Predicted Risks\n"]

    for pred in predictions[:5]:
        if isinstance(pred, dict):
            risk = pred.get("predicted_root_cause") or pred.get("risk", "")
            conf = pred.get("confidence", "")
            lines.append(f"- {risk} (confidence: {conf})")
        else:
            lines.append(f"- {pred}")

    return "\n".join(lines)


def _section_footer(ctx: dict) -> str:
    return (
        "---\n\n"
        f"_Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | "
        f"Investigation ID: `{ctx['investigation_id'][:12]}` | "
        f"Rounds: {ctx['investigation_rounds']}_"
    )


# ============================================================
# JSON Report
# ============================================================


def _render_json(ctx: dict) -> dict:
    """Render structured JSON report for machine consumption."""
    return {
        "metadata": {
            "service": ctx["service"],
            "namespace": ctx["namespace"],
            "severity": ctx["severity"],
            "investigation_id": ctx["investigation_id"],
            "investigation_rounds": ctx["investigation_rounds"],
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "needs_escalation": ctx["needs_escalation"],
        },
        "root_cause": {
            "summary": ctx["root_cause"],
            "confidence": ctx["root_cause_confidence"],
            "uncertainty": ctx["uncertainty_score"],
        },
        "evidence_confidence": {
            "weighted_score": ctx.get("weighted_confidence_score", 0.0),
            "label": ctx.get("confidence_label", ""),
            "breakdown": ctx.get("confidence_breakdown", {}),
        },
        "timeline": {
            "event_count": len(ctx["timeline"]),
            "first_failure": ctx["first_failure"],
            "cascading_depth": len(ctx["cascading_sequence"]),
            "escalation_points": len(ctx["escalation_points"]),
            "confidence": ctx["timeline_confidence"],
        },
        "dependencies": {
            "trace_edge_count": len(ctx["trace_edges"]),
            "bottleneck_count": len(ctx["bottleneck_services"]),
            "critical_service_count": len(ctx["critical_services"]),
            "cascading_paths": len(ctx["cascading_failure_paths"]),
        },
        "blast_radius": {
            "severity": ctx["blast_radius"].get("severity", "unknown") if isinstance(ctx["blast_radius"], dict) else "unknown",
            "impacted_count": len(ctx["blast_radius"].get("impacted_services", {})) if isinstance(ctx["blast_radius"], dict) else 0,
            "amplifier_count": len(ctx["blast_amplifiers"]),
        },
        "quality": {
            "rca_quality_score": ctx["rca_quality_score"],
            "evidence_count": ctx["evidence_count"],
            "historical_match_count": len(ctx["historical_matches"]),
        },
        "recommendations": [
            {"action": r.get("action", str(r)), "priority": r.get("priority", "medium")}
            if isinstance(r, dict) else {"action": str(r), "priority": "medium"}
            for r in ctx["recommendations"][:8]
        ],
        "predicted_risks": ctx["predicted_failures"][:3],
    }


# ============================================================
# Helpers
# ============================================================


def _derive_root_cause_from_failure_chain(state: dict) -> str:
    """Use Failure Intelligence Engine chain as primary root cause source."""
    chain = state.get("failure_chain") or {}
    summary = chain.get("summary", "")
    primary = chain.get("primary_root_cause") or {}

    if not primary:
        return ""

    svc      = primary.get("service") or primary.get("service_name") or ""
    category = primary.get("failure_category", "")
    signal   = primary.get("signal") or primary.get("description", "")[:120]
    prop_chain = chain.get("propagation_chain", [])

    if not svc and not signal:
        return ""

    parts = []
    if svc and category:
        parts.append(f"{svc} — {category}")
    elif svc:
        parts.append(svc)

    if signal:
        parts.append(signal)

    if prop_chain:
        chain_str = " → ".join(
            f"{p.get('service', '')}:{p.get('failure_category', '')}"
            if isinstance(p, dict) else str(p)
            for p in prop_chain[:3]
        )
        parts.append(f"Propagation: {chain_str}")

    return " | ".join(parts) if parts else ""


def _derive_root_cause_from_scoring(state: dict) -> str:
    """Build a root cause string from probabilistic scoring when LLM didn't produce one.
    Prefers upstream service + failure pattern. Never returns Undetermined if evidence exists."""
    rc_conf = state.get("root_cause_confidence") or {}
    service = rc_conf.get("service", "")
    confidence = rc_conf.get("confidence", 0.0)
    label = rc_conf.get("label", "")

    if not service or service == "unknown":
        # Last resort: use the top causal evidence item
        causal = state.get("causal_evidence") or state.get("ranked_evidence") or []
        if causal:
            top = causal[0]
            svc = (
                top.get("service") or top.get("service_name") or ""
            )
            signal = top.get("signal") or top.get("reason") or top.get("message") or ""
            if svc:
                return f"{svc} — {signal[:120]}" if signal else svc
        return "Undetermined"

    # Build description from top evidence for this service
    causal = state.get("causal_evidence") or []
    top_signal = ""
    for item in causal:
        item_svc = item.get("service") or item.get("service_name") or ""
        if item_svc == service:
            top_signal = item.get("signal") or item.get("reason") or item.get("message") or ""
            if top_signal:
                break

    if top_signal:
        return f"{service} triggered {top_signal[:120]} (confidence: {label})"
    return f"{service} (confidence: {label}, score: {confidence:.2f})"


def _fallback_confidence_label(state: dict) -> str:
    """Compute confidence label from top-level state when rca_report doesn't have it."""
    from src.graph.nodes.draft_rca import _resolve_confidence_label
    score = state.get("weighted_confidence_score", 0.0) or 0.0
    breakdown = state.get("confidence_breakdown", {}) or {}
    if score or breakdown:
        return _resolve_confidence_label(score, breakdown)
    return ""


def _fmt_time(timestamp: str) -> str:
    if not timestamp:
        return "—"
    try:
        ts = timestamp.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        return dt.strftime("%H:%M:%S")
    except Exception:
        return timestamp[:8] if len(timestamp) >= 8 else timestamp
