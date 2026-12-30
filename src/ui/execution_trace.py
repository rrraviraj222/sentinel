"""
Execution Trace UI - Clean enterprise investigation UX.
========================================================
Compact pipeline, agent cards, view modes, escalation card.
"""

import streamlit as st

# ── Internal nodes hidden from normal UI ──
_HIDDEN_NODES = {
    "parse_input", "context_followup", "user_memory_load",
    "registry_learning", "registry_build", "entity_validation",
    "set_direct_mode", "cache_lookup", "pre_route", "post_investigate",
    "hydrate_state", "context_resolver", "validate_registry",
    "k8s_container_resolution", "investigation_barrier",
    "collect_findings", "normalize_evidence", "trace_analysis",
    "temporal_evidence", "build_causal_graph", "predictive_analysis",
    "evidence_registry", "broaden_investigation", "evidence_confidence",
    "validate_rca", "rca_quality_grader", "budget", "prepare_retry",
    "escalation_decision", "rank_recommendations",
}

# ── User-friendly stage names ──
_STAGE_LABELS = {
    "parse_input": "Understanding",
    "context_followup": "Understanding",
    "user_memory_load": "Understanding",
    "environment_resolution": "Environment",
    "environment_context": "Environment",
    "entity_resolution": "Service Resolution",
    "registry_build": "Service Resolution",
    "entity_validation": "Service Resolution",
    "k8s_container_resolution": "Service Resolution",
    "set_direct_mode": "Routing",
    "start_investigation": "Starting Investigation",
    "gcp": "GCP Agent",
    "k8s": "Kubernetes Agent",
    "code": "Code Agent",
    "knowledge": "Knowledge Agent",
    "evidence_ranking": "Evidence Correlation",
    "causal_scoring": "Evidence Correlation",
    "evidence_fusion": "Evidence Correlation",
    "timeline_builder": "Timeline",
    "blast_radius": "Blast Radius",
    "draft_rca": "Generating RCA",
    "reflection": "Quality Check",
    "fix_rca": "Refining RCA",
    "final_rca": "Final RCA",
    "historical_learning": "Saving History",
    "direct_answer": "Generating Answer",
    "investigate": "Full Investigation",
}

# ── High-level pipeline stages (visible in Simple/Engineer) ──
VISIBLE_STAGES = [
    "Understanding",
    "Environment",
    "Service Resolution",
    "GCP Agent",
    "Kubernetes Agent",
    "Code Agent",
    "Knowledge Agent",
    "Evidence Correlation",
    "Timeline",
    "Final RCA",
]

_STATUS_ICONS = {
    "completed": "✓",
    "failed": "✗",
    "skipped": "—",
    "running": "◉",
    "pending": "○",
    "degraded": "◐",
}

_STATUS_COLORS = {
    "completed": "#1e8e3e",
    "failed": "#dc3545",
    "skipped": "#5f6368",
    "running": "#1a73e8",
    "pending": "#888",
    "degraded": "#faad14",
}

# ── Node reasons for debug mode ──
_NODE_REASONS = {
    "parse_input": "Extract service, time range, intent",
    "context_followup": "Check conversation context",
    "user_memory_load": "Load user preferences",
    "environment_resolution": "Resolve region/cluster/namespace",
    "entity_resolution": "Match input to canonical service",
    "set_direct_mode": "Classify domain for direct answer",
    "start_investigation": "Initialize investigation",
    "gcp": "Query GCP logs and metrics",
    "k8s": "Query Kubernetes cluster state",
    "code": "Analyze code changes and pipelines",
    "knowledge": "Search knowledge graph and similar incidents",
    "evidence_ranking": "Rank evidence by relevance",
    "causal_scoring": "Score causal relationships",
    "evidence_fusion": "Fuse evidence from all sources",
    "timeline_builder": "Build incident timeline",
    "blast_radius": "Determine blast radius",
    "draft_rca": "Generate draft RCA",
    "reflection": "Self-critique RCA quality",
    "fix_rca": "Fix RCA based on feedback",
    "final_rca": "Generate final report",
    "historical_learning": "Save to incident history",
    "direct_answer": "Format direct answer",
}


# ============================================================
# COMPACT PIPELINE (horizontal)
# ============================================================

def render_compact_pipeline(events: list[dict], view_mode: str = "engineer"):
    """Render compact horizontal pipeline with stage status."""
    if not events:
        return

    # Map events to high-level stages
    stage_status = _compute_stage_status(events)

    # Filter stages based on what actually ran
    active_stages = [s for s in VISIBLE_STAGES if stage_status.get(s, "pending") != "pending"]
    if not active_stages:
        active_stages = VISIBLE_STAGES[:3]  # Show at least first 3

    # Horizontal pipeline
    html_parts = ['<div style="display:flex;gap:3px;flex-wrap:wrap;margin:8px 0;align-items:center;">']
    for stage in active_stages:
        status = stage_status.get(stage, "pending")
        color = _STATUS_COLORS.get(status, "#888")
        icon = _STATUS_ICONS.get(status, "○")
        bg = f"{color}22"
        html_parts.append(
            f"<div style='background:{bg};border:1px solid {color};color:{color};"
            f"padding:4px 10px;border-radius:14px;font-size:0.72em;font-weight:500;"
            f"white-space:nowrap;'>{icon} {stage}</div>"
        )
    html_parts.append("</div>")
    st.markdown("".join(html_parts), unsafe_allow_html=True)


def _compute_stage_status(events: list[dict]) -> dict:
    """Map raw events to high-level stage statuses."""
    # Get latest status per node
    node_status = {}
    for ev in events:
        node_status[ev.get("node", "")] = ev.get("status", "pending")

    # Map to stages
    stage_status = {}
    for node, status in node_status.items():
        stage = _STAGE_LABELS.get(node)
        if not stage:
            continue
        current = stage_status.get(stage, "pending")
        # Priority: failed > running > degraded > completed > skipped > pending
        priority = {"failed": 5, "running": 4, "degraded": 3, "completed": 2, "skipped": 1, "pending": 0}
        if priority.get(status, 0) > priority.get(current, 0):
            stage_status[stage] = status

    return stage_status


# ============================================================
# AGENT SUMMARY CARDS
# ============================================================

def render_agent_cards(events: list[dict], state: dict):
    """Render clean agent summary cards for Engineer mode."""
    agent_nodes = ["gcp", "k8s", "code", "knowledge"]
    node_events = {ev["node"]: ev for ev in events if ev.get("node") in agent_nodes}

    if not node_events:
        return

    cols = st.columns(len(agent_nodes))
    for i, agent in enumerate(agent_nodes):
        with cols[i]:
            ev = node_events.get(agent)
            _render_agent_card(agent, ev, state)


def _render_agent_card(agent: str, event: dict | None, state: dict):
    """Render a single agent card."""
    labels = {"gcp": "GCP Agent", "k8s": "Kubernetes Agent", "code": "Code Agent", "knowledge": "Knowledge Agent"}
    label = labels.get(agent, agent.upper())

    if not event:
        status = "skipped"
        duration = ""
        summary = ""
    else:
        status = event.get("status", "skipped")
        dur_ms = event.get("duration_ms", 0)
        duration = f"{dur_ms/1000:.1f}s" if dur_ms > 1000 else f"{dur_ms:.0f}ms"
        summary = event.get("summary", "")

    color = _STATUS_COLORS.get(status, "#5f6368")
    icon = _STATUS_ICONS.get(status, "○")

    # Evidence count
    findings_key = f"{agent}_findings"
    findings = state.get(findings_key)
    ev_count = 0
    if findings and isinstance(findings, dict):
        for v in findings.values():
            if isinstance(v, list):
                ev_count += len(v)
                break
        if not ev_count:
            ev_count = len(findings)

    # Key finding
    key_finding = ""
    if summary:
        key_finding = summary[:60]
    elif findings and isinstance(findings, dict):
        for key in ("summary", "finding", "description", "root_cause"):
            if findings.get(key):
                key_finding = str(findings[key])[:60]
                break

    st.markdown(
        f"<div style='border:1px solid {color};border-radius:8px;padding:12px;"
        f"min-height:120px;background:{color}08;'>"
        f"<div style='color:{color};font-weight:600;font-size:0.82em;'>{icon} {label}</div>"
        f"<div style='font-size:0.7em;color:#888;margin-top:4px;'>{status} • {duration}</div>"
        + (f"<div style='font-size:0.72em;margin-top:6px;color:#ccc;'>{key_finding}</div>" if key_finding else "")
        + (f"<div style='font-size:0.68em;margin-top:4px;color:#888;'>{ev_count} signals</div>" if ev_count else "")
        + "</div>",
        unsafe_allow_html=True,
    )


# ============================================================
# BEHIND THE SCENES (Deep Debug)
# ============================================================

def render_behind_the_scenes(events: list[dict], auto_expand: bool = False):
    """Render full debug execution trace. Collapsed by default."""
    if not events:
        return

    with st.expander("Behind the scenes", expanded=auto_expand):
        # Summary line
        node_final = _dedupe_events(events)
        completed = sum(1 for e in node_final if e["status"] == "completed")
        failed = sum(1 for e in node_final if e["status"] == "failed")
        total_ms = sum(e.get("duration_ms", 0) for e in node_final if e["status"] == "completed")

        st.caption(
            f"✓ {completed} completed · ✗ {failed} failed · ⏱ {total_ms/1000:.1f}s total"
        )

        # Full event list
        for ev in node_final:
            node = ev.get("node", "")
            status = ev.get("status", "pending")
            color = _STATUS_COLORS.get(status, "#888")
            icon = _STATUS_ICONS.get(status, "○")
            dur = ev.get("duration_ms", 0)
            dur_str = f"{dur:.0f}ms" if dur else ""
            reason = ev.get("reason") or _NODE_REASONS.get(node, "")
            summary = ev.get("summary", "")
            tool = ev.get("tool", "")
            ts = ev.get("timestamp", 0)

            parts = [
                f"<div style='border-left:2px solid {color};padding:3px 10px;margin:3px 0;font-size:0.78em;'>",
                f"<span style='color:{color};font-weight:600;'>{icon} {node}</span>",
                f"<span style='color:#666;margin-left:8px;'>{dur_str}</span>",
            ]
            if ts:
                parts.append(f"<span style='color:#555;margin-left:8px;font-size:0.85em;'>+{ts:.1f}s</span>")
            if reason:
                parts.append(f"<br><span style='color:#888;font-size:0.9em;'>Reason: {reason}</span>")
            if tool:
                parts.append(f"<br><span style='color:#888;font-size:0.9em;'>Tool: {tool}</span>")
            if summary:
                parts.append(f"<br><span style='color:#aaa;font-size:0.9em;'>→ {summary[:120]}</span>")
            parts.append("</div>")
            st.markdown("".join(parts), unsafe_allow_html=True)


# ============================================================
# ESCALATION CARD
# ============================================================

def render_escalation_card(state: dict) -> str | None:
    """Render escalation recommendation card. Returns 'investigate' or 'dismiss' or None."""
    reason = state.get("direct_escalation_reason") or ""
    if isinstance(reason, list):
        reason = " • ".join(reason[:3])

    confidence = state.get("weighted_confidence_score") or state.get("confidence", "")
    service = (state.get("parsed_input") or {}).get("service_name", "")

    if isinstance(confidence, float) and confidence <= 1:
        conf_display = f"{confidence:.0%}"
    else:
        conf_display = str(confidence or "N/A")

    st.markdown(
        f"<div style='border:2px solid #fd7e14;border-radius:10px;padding:16px;margin:16px 0;"
        f"background:#fd7e1409;'>"
        f"<div style='font-size:1em;font-weight:600;color:#fd7e14;'>⚠️ Investigation Recommended</div>"
        f"<div style='font-size:0.85em;margin-top:10px;line-height:1.6;'>"
        f"<b>Service:</b> {service}<br>"
        f"<b>Reason:</b> {reason}<br>"
        f"<b>Confidence:</b> {conf_display}"
        f"</div>"
        f"</div>",
        unsafe_allow_html=True,
    )

    col1, col2, _ = st.columns([2, 2, 4])
    with col1:
        if st.button("🔍 Run Full Investigation", type="primary", use_container_width=True):
            return "investigate"
    with col2:
        if st.button("Dismiss", use_container_width=True):
            return "dismiss"
    return None


# ============================================================
# TELEMETRY WINDOW WARNING
# ============================================================

def render_telemetry_warning(state: dict):
    """Show warning if requested time window differs from available telemetry."""
    parsed = state.get("parsed_input") or {}
    requested_time = parsed.get("time_range") or parsed.get("incident_time", "")
    rca = state.get("rca_report") or {}

    # Detect from RCA text
    rca_text = str(rca.get("summary", "")) + str(rca.get("root_cause", ""))
    has_gap = any(phrase in rca_text.lower() for phrase in (
        "unavailable", "historical", "retention", "not possible due to",
        "cannot be confirmed", "missing historical",
    ))

    if not has_gap:
        return

    st.markdown(
        "<div style='border:1px solid #faad14;border-radius:8px;padding:12px;margin:8px 0;"
        "background:#faad1409;font-size:0.82em;'>"
        "⚠️ <b>Telemetry Gap Detected</b><br>"
        "<span style='color:#bbb;'>Historical metrics for the requested incident window may be "
        "unavailable due to retention or tooling limits. Conclusions are based on currently "
        "available telemetry.</span>"
        "</div>",
        unsafe_allow_html=True,
    )


# ============================================================
# LIVE STREAMING STATUS
# ============================================================

def render_live_status(placeholder, message: str, events: list[dict] | None = None):
    """Render live status during backend execution with animated indicator."""
    html = f"""
    <div style="display:flex;align-items:center;gap:12px;padding:12px 0;">
        <div class="sentinel-loader">
            <span></span><span></span><span></span>
        </div>
        <div style="font-size:0.9em;color:#4a5568;">
            <b>{message}</b>
        </div>
    </div>
    <style>
        .sentinel-loader {{
            display:flex;gap:4px;align-items:center;
        }}
        .sentinel-loader span {{
            width:8px;height:8px;border-radius:50%;
            background:linear-gradient(135deg,#667eea,#764ba2);
            animation:bounce 1.4s ease-in-out infinite;
        }}
        .sentinel-loader span:nth-child(2) {{ animation-delay:0.2s; }}
        .sentinel-loader span:nth-child(3) {{ animation-delay:0.4s; }}
        @keyframes bounce {{
            0%,80%,100% {{ transform:scale(0.6);opacity:0.4; }}
            40% {{ transform:scale(1.0);opacity:1; }}
        }}
    </style>
    """

    if events:
        completed = [e for e in events if e.get("status") == "completed" and e.get("summary")]
        for ev in completed[-3:]:
            stage = _STAGE_LABELS.get(ev["node"], ev["node"])
            html += (
                f"<div style='font-size:0.75em;color:#1e8e3e;margin-left:38px;'>"
                f"✓ {stage}: {ev['summary'][:60]}</div>"
            )
        running = [e for e in events if e.get("status") == "running"]
        if running:
            current = _STAGE_LABELS.get(running[-1]["node"], running[-1]["node"])
            html += (
                f"<div style='font-size:0.75em;color:#1a73e8;margin-left:38px;'>"
                f"◉ {current}...</div>"
            )

    placeholder.markdown(html, unsafe_allow_html=True)


# ============================================================
# HELPERS
# ============================================================

def _dedupe_events(events: list[dict]) -> list[dict]:
    """Keep latest event per node, ordered by first appearance."""
    seen = {}
    order = []
    for ev in events:
        node = ev.get("node", "")
        if node not in seen:
            order.append(node)
        seen[node] = ev
    return [seen[n] for n in order]
