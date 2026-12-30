"""
UI Components - Enterprise RCA Investigation Console
=====================================================
Answer-first layout. Reasoning optional. Debugging expandable.
"""

import json
import streamlit as st
import streamlit.components.v1 as st_components

from src.ui.execution_trace import (
    render_agent_cards,
    render_behind_the_scenes,
    render_compact_pipeline,
    render_escalation_card,
    render_telemetry_warning,
)

# ============================================================
# SEVERITY STYLING
# ============================================================

SEVERITY_COLORS = {
    "critical": "#dc3545",
    "high": "#fd7e14",
    "medium": "#ffc107",
    "low": "#0d6efd",
    "info": "#6c757d",
}


def severity_badge(level: str) -> str:
    level_lower = (level or "info").lower()
    color = SEVERITY_COLORS.get(level_lower, "#6c757d")
    return (
        f"<span style='background:{color};color:white;padding:2px 8px;"
        f"border-radius:4px;font-size:0.72em;font-weight:600;'>"
        f"{level_lower.upper()}</span>"
    )


# ============================================================
# PIPELINE STAGES (for streaming simulation)
# ============================================================

PIPELINE_STAGES = [
    ("parse_input", "Understanding"),
    ("environment_context", "Environment"),
    ("entity_resolution", "Service Resolution"),
    ("gcp", "GCP Agent"),
    ("k8s", "Kubernetes Agent"),
    ("code", "Code Agent"),
    ("knowledge", "Knowledge Agent"),
    ("evidence_ranking", "Evidence Correlation"),
    ("timeline", "Timeline"),
    ("final_rca", "Final RCA"),
]


def render_streaming_stages(placeholder, stage_index: int):
    """Render streaming progress indicator."""
    if stage_index >= len(PIPELINE_STAGES):
        placeholder.empty()
        return
    current = PIPELINE_STAGES[stage_index][1]
    placeholder.markdown(
        f"<div style='font-size:0.8em;color:#1a73e8;'>◉ {current}...</div>",
        unsafe_allow_html=True,
    )


# ============================================================
# MAIN RENDER: ANSWER-FIRST LAYOUT
# ============================================================

def render_investigation_result(state: dict, events: list[dict], duration_s: float | None, view_mode: str = "engineer"):
    """
    Master render function. Answer-first layout:
    1. Investigation Header
    2. Answer / RCA Summary (hero)
    3. Telemetry Warning
    4. Escalation Card
    5. Pipeline Progress
    6. Agent Cards (engineer+)
    7. Evidence Tabs (engineer+)
    8. Behind the Scenes (debug only)
    """
    rca = state.get("rca_report") or {}

    # ── 1. Investigation Header ──
    _render_investigation_header(state, duration_s)

    # ── 2. Hero Answer ──
    _render_hero_answer(rca, state)

    # ── 3. Telemetry Warning ──
    render_telemetry_warning(state)

    # ── 4. Recommendations ──
    if view_mode != "simple" or rca.get("recommendations"):
        _render_recommendations(rca, state)

    # ── 5. Pipeline Progress ──
    if events and view_mode != "simple":
        render_compact_pipeline(events, view_mode)

    # ── 6. Agent Cards (engineer+) ──
    if view_mode in ("engineer", "debug") and events:
        render_agent_cards(events, state)

    # ── 7. Evidence Tabs (engineer+) ──
    if view_mode in ("engineer", "debug"):
        _render_visual_tabs(state)

    # ── 8. Export ──
    if view_mode != "simple":
        render_export_actions(state)

    # ── 9. Behind the Scenes (debug) ──
    if events:
        render_behind_the_scenes(events, auto_expand=(view_mode == "debug"))


# ============================================================
# INVESTIGATION HEADER
# ============================================================

def _render_investigation_header(state: dict, duration_s: float | None):
    """Compact header card with key metadata."""
    rca = state.get("rca_report") or {}
    parsed = state.get("parsed_input") or {}

    title = (
        rca.get("incident_title") or rca.get("title")
        or parsed.get("summary")
        or state.get("raw_input", "Investigation")[:60]
    )
    severity = rca.get("severity") or parsed.get("severity") or "investigate"
    confidence = rca.get("confidence_label") or ""
    weighted = state.get("weighted_confidence_score")
    namespace = state.get("resolved_namespace") or state.get("active_namespace") or parsed.get("namespace", "")
    root_svc = (
        (state.get("root_cause_confidence") or {}).get("service")
        or rca.get("root_cause_service")
        or state.get("active_service")
        or parsed.get("service_name", "")
    )

    sev_color = SEVERITY_COLORS.get(str(severity).lower(), "#6c757d")

    # Confidence display
    if isinstance(weighted, float) and weighted <= 1:
        conf_display = f"{weighted:.0%}"
    elif confidence:
        conf_display = confidence
    else:
        conf_display = "—"

    dur_display = f"{duration_s:.1f}s" if duration_s else "—"

    st.markdown(
        f"<div style='background:#f6f8fa;border:1px solid #d0d7de;border-radius:8px;"
        f"padding:14px 18px;margin-bottom:12px;'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;'>"
        f"<div style='flex:1;min-width:200px;'>"
        f"<div style='font-size:1em;font-weight:600;color:#1f2328;'>{title}</div>"
        f"<div style='font-size:0.75em;color:#656d76;margin-top:3px;'>"
        f"{root_svc}{' • ' + namespace if namespace else ''}</div>"
        f"</div>"
        f"<div style='display:flex;gap:12px;align-items:center;flex-wrap:wrap;'>"
        f"<span style='background:{sev_color};color:#fff;padding:3px 10px;border-radius:4px;"
        f"font-size:0.72em;font-weight:600;'>{str(severity).upper()}</span>"
        f"<span style='font-size:0.8em;color:#656d76;'>🎯 {conf_display}</span>"
        f"<span style='font-size:0.8em;color:#656d76;'>⏱ {dur_display}</span>"
        f"</div>"
        f"</div>"
        f"</div>",
        unsafe_allow_html=True,
    )


# ============================================================
# HERO ANSWER
# ============================================================

def _render_hero_answer(rca: dict, state: dict):
    """Render the primary answer as the hero section."""
    # Executive Summary
    summary = rca.get("summary") or rca.get("incident_summary", "")
    if summary:
        st.markdown(summary)

    # Root Cause
    root_cause = (
        rca.get("root_cause")
        or rca.get("probable_root_cause")
        or state.get("probable_root_cause")
        or ""
    )
    if root_cause:
        st.markdown(
            f"<div style='border-left:3px solid #dc3545;padding:8px 14px;margin:10px 0;"
            f"background:#dc354509;border-radius:0 6px 6px 0;'>"
            f"<div style='font-size:0.75em;color:#dc3545;font-weight:600;margin-bottom:4px;'>ROOT CAUSE</div>"
            f"<div style='font-size:0.88em;'>{root_cause}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

    # Customer Impact
    impact = rca.get("customer_impact") or rca.get("impact", "")
    if impact:
        st.markdown(
            f"<div style='border-left:3px solid #fd7e14;padding:8px 14px;margin:10px 0;"
            f"background:#fd7e1409;border-radius:0 6px 6px 0;'>"
            f"<div style='font-size:0.75em;color:#fd7e14;font-weight:600;margin-bottom:4px;'>CUSTOMER IMPACT</div>"
            f"<div style='font-size:0.85em;'>{impact}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )


# ============================================================
# RECOMMENDATIONS
# ============================================================

def _render_recommendations(rca: dict, state: dict):
    """Render recommendations as clean list."""
    recs = rca.get("recommendations") or state.get("ranked_recommendations") or []
    if not recs:
        return

    st.markdown(
        "<div style='font-size:0.82em;font-weight:600;margin-top:12px;margin-bottom:6px;'>"
        "Recommendations</div>",
        unsafe_allow_html=True,
    )
    for rec in recs[:6]:
        if isinstance(rec, dict):
            title = rec.get("title") or rec.get("action") or rec.get("recommendation", "")
            priority = rec.get("priority", "medium")
            st.markdown(f"- {severity_badge(priority)} {title}", unsafe_allow_html=True)
        else:
            st.markdown(f"- {rec}")


# ============================================================
# VISUAL TABS (Engineer mode)
# ============================================================

def _render_visual_tabs(state: dict):
    """Render tabbed investigation view with 7 tabs."""
    from src.ui.visualizations import render_trace_waterfall, render_visual_timeline
    from src.ui.charts import render_metric_charts
    from src.ui.graphs import render_blast_radius, render_dependency_graph

    tab_names = ["Summary", "Metrics", "Timeline", "Dependencies", "Blast Radius", "Traces", "Evidence"]
    tabs = st.tabs(tab_names)

    with tabs[0]:
        _render_summary_tab(state)

    with tabs[1]:
        render_metric_charts(state)

    with tabs[2]:
        render_visual_timeline(state)

    with tabs[3]:
        render_dependency_graph(state)

    with tabs[4]:
        render_blast_radius(state)

    with tabs[5]:
        render_trace_waterfall(state)

    with tabs[6]:
        render_evidence_tabs(state)


# ============================================================
# SUMMARY TAB
# ============================================================

def _render_summary_tab(state: dict):
    """Render summary tab with key investigation findings at a glance."""
    rca = state.get("rca_report") or {}

    # Investigation Window
    incident_window = state.get("incident_window")
    if incident_window and not isinstance(incident_window, str):
        try:
            st.markdown(
                f"<div style='background:#f6f8fa;border:1px solid #d0d7de;border-radius:6px;"
                f"padding:10px 14px;margin-bottom:10px;font-size:0.8em;'>"
                f"<span style='color:#656d76;'>🕐 User window:</span> "
                f"<code>{incident_window.user_start.strftime('%Y-%m-%d %H:%M')}Z</code> → "
                f"<code>{incident_window.user_end.strftime('%Y-%m-%d %H:%M')}Z</code>"
                f"&nbsp;&nbsp;&nbsp;"
                f"<span style='color:#656d76;'>🔍 Investigation window:</span> "
                f"<code>{incident_window.investigation_start.strftime('%Y-%m-%d %H:%M')}Z</code> → "
                f"<code>{incident_window.investigation_end.strftime('%Y-%m-%d %H:%M')}Z</code>"
                f"&nbsp;&nbsp;<span style='color:#656d76;font-size:0.9em;'>"
                f"(+{incident_window.lookback_hours}h lookback)</span>"
                f"</div>",
                unsafe_allow_html=True,
            )
        except AttributeError:
            pass

    # Key metrics row
    cols = st.columns(4)
    with cols[0]:
        evidence_count = len(state.get("ranked_evidence") or [])
        st.metric("Evidence Items", evidence_count)
    with cols[1]:
        timeline_count = len(state.get("incident_timeline") or state.get("timeline") or [])
        st.metric("Timeline Events", timeline_count)
    with cols[2]:
        agents = state.get("completed_investigations") or state.get("agent_called") or []
        st.metric("Agents Used", len(agents))
    with cols[3]:
        recs = rca.get("recommendations") or state.get("ranked_recommendations") or []
        st.metric("Recommendations", len(recs))

    # Root cause confidence breakdown
    breakdown = state.get("confidence_breakdown") or {}
    if breakdown:
        st.markdown("**Confidence Breakdown:**")
        for factor, score in list(breakdown.items())[:6]:
            if isinstance(score, (int, float)) and score >= 0:
                pct = int(score * 100) if score <= 1 else int(score)
                pct = max(0, min(pct, 100))  # clamp to [0, 100]
                st.progress(pct / 100, text=f"{factor}: {pct}%")

    # First failure event
    first_failure = state.get("first_failure_event") or {}
    if isinstance(first_failure, dict) and first_failure.get("timestamp"):
        st.markdown(
            f"**First Failure:** `{first_failure['timestamp']}` — "
            f"{first_failure.get('service', '')} {first_failure.get('event', '')}"
        )

    # Cascading sequence summary
    cascading = state.get("cascading_sequence") or []
    if cascading:
        seen_svcs: set = set()
        unique_cascade = []
        for c in cascading:
            svc = c.get("service", str(c)) if isinstance(c, dict) else str(c)
            if svc and svc not in seen_svcs:
                seen_svcs.add(svc)
                unique_cascade.append(svc)
        if unique_cascade:
            chain = " → ".join(unique_cascade[:6])
            st.markdown(f"**Cascade Chain:** {chain}")


# ============================================================
# EVIDENCE TABS
# ============================================================

def render_evidence_tabs(state: dict):
    """Render evidence as readable cards grouped by source."""
    tab_names = ["Logs", "Kubernetes", "Code/GitLab", "Similar Incidents"]
    tabs = st.tabs(tab_names)

    with tabs[0]:
        gcp = state.get("gcp_findings") or state.get("raw_gcp_evidence")
        if gcp:
            _render_evidence_source(gcp)
        else:
            st.caption("No log evidence available.")

    with tabs[1]:
        k8s = state.get("k8s_findings") or state.get("raw_k8s_evidence")
        if k8s:
            _render_evidence_source(k8s)
        else:
            st.caption("No Kubernetes evidence available.")

    with tabs[2]:
        code = state.get("code_findings")
        if code:
            _render_evidence_source(code)
        else:
            st.caption("No code evidence available.")

    with tabs[3]:
        similar = state.get("similar_incidents") or state.get("semantic_incidents") or []
        knowledge = state.get("knowledge_findings")
        if similar:
            for inc in similar[:8]:
                if isinstance(inc, dict):
                    title = inc.get("summary") or inc.get("incident_id", str(inc))
                    sev = inc.get("severity", "info")
                    with st.expander(f"{severity_badge(sev)} {title[:60]}", expanded=False):
                        st.json(inc)
                else:
                    st.markdown(f"- {inc}")
        elif knowledge:
            _render_evidence_source(knowledge)
        else:
            st.caption("No similar incidents found.")


def _render_evidence_source(data):
    """Render evidence from a source as readable cards."""
    if isinstance(data, dict):
        items = data.get("findings") or data.get("events") or data.get("logs") or data.get("evidence") or []
        if items and isinstance(items, list):
            for item in items[:12]:
                _render_evidence_card(item)
        else:
            # Show dict fields as cards
            for key, val in list(data.items())[:8]:
                if key.startswith("_") or not val:
                    continue
                if isinstance(val, list) and val:
                    with st.expander(f"{key} ({len(val)} items)", expanded=False):
                        for item in val[:8]:
                            _render_evidence_card(item)
                elif isinstance(val, dict):
                    with st.expander(key, expanded=False):
                        st.json(val)
                elif isinstance(val, str) and len(val) > 10:
                    st.markdown(f"**{key}:** {val[:200]}")
    elif isinstance(data, list):
        for item in data[:12]:
            _render_evidence_card(item)
    else:
        st.text(str(data)[:1000])


def _render_evidence_card(item):
    """Render a single evidence item as a readable card."""
    if isinstance(item, dict):
        title = (
            item.get("title") or item.get("message") or item.get("description")
            or item.get("event") or item.get("summary") or str(item)[:60]
        )
        sev = item.get("severity", "info")
        source = item.get("source", "")
        service = item.get("service", "")
        ts = item.get("timestamp", item.get("time", ""))

        # Card header — plain text (st.expander doesn't support HTML)
        sev_icon = {"critical": "🔴", "error": "🟠", "warning": "🟡", "high": "🟠"}.get(str(sev).lower(), "⚪")
        meta_parts = []
        if source:
            meta_parts.append(source)
        if service:
            meta_parts.append(service)
        if ts:
            meta_parts.append(str(ts)[:19])

        label = f"{sev_icon} {title[:80]}" + (f" — {' • '.join(meta_parts)}" if meta_parts else "")

        with st.expander(label, expanded=False):
            # Key fields
            for key in ("service", "container", "source", "timestamp", "trace_id", "confidence", "severity"):
                if item.get(key):
                    st.markdown(f"**{key}:** `{item[key]}`")
            # Raw
            st.json(item)
    else:
        st.markdown(f"- {str(item)[:200]}")


# ============================================================
# EXPORT ACTIONS
# ============================================================

def render_export_actions(state: dict):
    """Render export buttons."""
    rca = state.get("rca_report") or {}
    if not rca and not state.get("final_markdown"):
        return

    # Use investigation_id for unique keys — prevents duplicate element ID crash
    # when multiple investigations render in the same Streamlit session
    uid = state.get("investigation_id", "")[:8] or id(state)

    st.markdown("---")
    cols = st.columns(4)

    with cols[0]:
        md = export_rca_markdown(state)
        if md:
            st.download_button("📄 Markdown", data=md, file_name="rca_report.md",
                             mime="text/markdown", use_container_width=True,
                             key=f"dl_md_{uid}")

    with cols[1]:
        json_str = json.dumps(rca, default=str, indent=2) if rca else "{}"
        st.download_button("📋 JSON", data=json_str, file_name="rca_report.json",
                         mime="application/json", use_container_width=True,
                         key=f"dl_json_{uid}")

    with cols[2]:
        timeline = state.get("incident_timeline") or state.get("timeline") or []
        if timeline:
            tl_text = "\n".join(
                f"- {e.get('timestamp', '')} {e.get('description', e.get('event', str(e)))}"
                if isinstance(e, dict) else f"- {e}" for e in timeline[:15]
            )
            st.download_button("📅 Timeline", data=tl_text, file_name="timeline.txt",
                             mime="text/plain", use_container_width=True,
                             key=f"dl_tl_{uid}")

    with cols[3]:
        recs = rca.get("recommendations") or state.get("ranked_recommendations") or []
        if recs:
            recs_text = "\n".join(
                f"- [{r.get('priority', '')}] {r.get('title', r.get('action', str(r)))}"
                if isinstance(r, dict) else f"- {r}" for r in recs
            )
            st.download_button("💡 Recommendations", data=recs_text, file_name="recommendations.txt",
                             mime="text/plain", use_container_width=True,
                             key=f"dl_rec_{uid}")


def export_rca_markdown(state: dict) -> str:
    """Generate downloadable markdown from RCA state."""
    rca = state.get("rca_report") or {}
    lines = ["# RCA Report\n"]

    if rca.get("summary") or rca.get("incident_summary"):
        lines.append(f"## Summary\n{rca.get('summary') or rca.get('incident_summary')}\n")

    if rca.get("root_cause") or rca.get("probable_root_cause") or state.get("probable_root_cause"):
        lines.append(f"## Root Cause\n{rca.get('root_cause') or rca.get('probable_root_cause') or state.get('probable_root_cause')}\n")

    confidence = rca.get("confidence_label") or ""
    weighted = state.get("weighted_confidence_score")
    if confidence:
        pct = f" ({weighted:.0%})" if isinstance(weighted, (int, float)) and weighted <= 1 else ""
        lines.append(f"## Confidence\n{confidence}{pct}\n")

    if rca.get("customer_impact") or rca.get("impact"):
        lines.append(f"## Customer Impact\n{rca.get('customer_impact') or rca.get('impact')}\n")

    timeline = state.get("incident_timeline") or state.get("timeline") or []
    if timeline:
        lines.append("## Timeline\n")
        for event in timeline[:12]:
            if isinstance(event, dict):
                ts = event.get("timestamp", event.get("time", ""))
                desc = event.get("description", event.get("event", str(event)))
                lines.append(f"- `{ts}` {desc}")
            else:
                lines.append(f"- {event}")
        lines.append("")

    recs = rca.get("recommendations") or state.get("ranked_recommendations") or []
    if recs:
        lines.append("## Recommendations\n")
        for rec in recs:
            if isinstance(rec, dict):
                lines.append(f"- [{rec.get('priority', '')}] {rec.get('title') or rec.get('action', str(rec))}")
            else:
                lines.append(f"- {rec}")
        lines.append("")

    if len(lines) <= 2:
        md = state.get("final_markdown", "")
        if md:
            return md

    return "\n".join(lines)


# ============================================================
# PLAIN TEXT FALLBACK
# ============================================================

def render_plain_response(state: dict) -> bool:
    """Render plain text response when no structured RCA is available."""
    direct = state.get("direct_answer") or state.get("final_answer")
    if direct:
        st.markdown(direct)
        return True

    md = state.get("final_markdown")
    if md:
        st.markdown(md)
        return True

    if state.get("environment_confirmation_required"):
        namespaces = state.get("available_namespaces", [])
        st.warning("Please select a namespace:")
        for i, ns in enumerate(sorted(set(namespaces)), 1):
            st.markdown(f"{i}. `{ns}`")
        return True

    if state.get("entity_confirmation_required"):
        canonical = state.get("canonical_service_name", "")
        candidates = state.get("entity_candidates", [])
        st.warning(f"Did you mean **{canonical}**?")
        if candidates:
            for c in candidates[:5]:
                name = c.get("canonical", str(c)) if isinstance(c, dict) else str(c)
                st.markdown(f"- `{name}`")
        return True

    return False


# ============================================================
# PROGRESS TRACKER (legacy compat)
# ============================================================

def render_progress_tracker(completed_nodes: list, current_stage: str | None = None):
    """Compact progress tracker for completed nodes."""
    if not completed_nodes:
        return
    completed_set = set(completed_nodes)
    html_parts = ['<div style="display:flex;gap:3px;flex-wrap:wrap;margin:6px 0;">']
    for key, label in PIPELINE_STAGES:
        if key in completed_set:
            bg, icon = "#1e8e3e", "✓"
        elif key == current_stage:
            bg, icon = "#1a73e8", "◉"
        else:
            bg, icon = "#3c4043", "○"
        html_parts.append(
            f"<div style='background:{bg};color:white;padding:3px 8px;"
            f"border-radius:10px;font-size:0.68em;white-space:nowrap;'>"
            f"{icon} {label}</div>"
        )
    html_parts.append("</div>")
    st.markdown("".join(html_parts), unsafe_allow_html=True)


# ============================================================
# INVESTIGATION METRICS (legacy compat)
# ============================================================

def render_investigation_metrics(state: dict, duration_s: float | None = None):
    """Compact investigation metrics."""
    completed = state.get("completed_nodes", []) or []
    ranked = state.get("ranked_evidence", []) or []
    confidence = state.get("weighted_confidence_score")

    cols = st.columns(4)
    with cols[0]:
        st.metric("Duration", f"{duration_s:.1f}s" if duration_s else "—")
    with cols[1]:
        st.metric("Nodes", len(completed))
    with cols[2]:
        st.metric("Evidence", len(ranked))
    with cols[3]:
        if isinstance(confidence, float) and confidence <= 1:
            st.metric("Confidence", f"{confidence:.0%}")
        else:
            st.metric("Confidence", str(confidence or "—"))


# ============================================================
# LEGACY COMPAT EXPORTS
# ============================================================

def render_agent_timeline(state: dict):
    """Legacy compat - now handled by render_agent_cards."""
    pass


def render_rca_report(state: dict):
    """Legacy compat - now handled by render_investigation_result."""
    pass


def render_rca_visual_tabs(state: dict, duration_s: float | None = None):
    """Legacy compat - delegates to render_investigation_result."""
    from src.core.execution_events import get_events
    events = get_events()
    view_mode = st.session_state.get("view_mode", "engineer")
    render_investigation_result(state, events, duration_s, view_mode)
