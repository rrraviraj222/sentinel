"""
Result Renderer
================
Structured UI rendering for the production flow.

Functions:
    render_mode_badge(result)           — shows FULL_INCIDENT / K8S_ONLY / etc.
    render_investigation_progress(events) — live step-by-step progress
    render_full_incident_result(result, view_mode) — structured RCA sections
    render_direct_result(result, view_mode) — direct agent answer sections
    render_metadata_panel(result, duration_s) — agents, tools, time window, stop reason
    render_debug_panel(result)          — intent router, budget, T0, pivot (debug only)
"""
from __future__ import annotations

import streamlit as st
from src.core.event_stream import build_progress_summary, STAGE_DISPLAY

# ── Mode display config ───────────────────────────────────────────────────────

_MODE_LABELS = {
    "FULL_INCIDENT":  ("Full Investigation", "#dc3545"),
    "K8S_ONLY":       ("Kubernetes",         "#0d6efd"),
    "GCP_ONLY":       ("GCP",                "#fd7e14"),
    "CODE_ONLY":      ("Code / GitLab",      "#6f42c1"),
    "KNOWLEDGE_ONLY": ("Knowledge Graph",    "#20c997"),
    "GENERAL_CHAT":   ("General Chat",       "#6c757d"),
    "PIPELINE_FAILURE": ("Pipeline Investigation", "#e85d04"),
    "direct":         ("Direct Query",       "#0d6efd"),
    "investigate":    ("Full Investigation", "#dc3545"),
}

_CONFIDENCE_COLORS = {
    "high":   "#1e8e3e",
    "medium": "#fd7e14",
    "low":    "#dc3545",
    "HIGH_CONFIDENCE":        "#1e8e3e",
    "MEDIUM_CONFIDENCE":      "#fd7e14",
    "LOW_CONFIDENCE":         "#dc3545",
    "DEGRADED_OBSERVABILITY": "#6c757d",
}

# ── Investigation progress steps ──────────────────────────────────────────────

_FULL_INCIDENT_STEPS = [
    ("parse_input",       "Parsing query"),
    ("entity_resolution", "Resolving service"),
    ("gcp",               "Running GCP agent"),
    ("k8s",               "Running K8s agent"),
    ("code",              "Running Code agent"),
    ("knowledge",         "Running Knowledge agent"),
    ("evidence_ranking",  "Ranking evidence"),
    ("detect_t0",         "Detecting T0"),
    ("dependency_pivot",  "Checking dependency chain"),
    ("draft_rca",         "Generating RCA"),
    ("rca_quality_grader","Grading RCA"),
    ("final_rca",         "Finalizing report"),
]

_DIRECT_STEPS = [
    ("parse_input",      "Parsing query"),
    ("run_agent",        "Running agent"),
    ("format_answer",    "Formatting answer"),
]


# ── Public API ────────────────────────────────────────────────────────────────

def render_stream_progress(run_id: str, mode: str = "FULL_INCIDENT") -> None:
    """
    Render a live progress timeline from the event stream.

    Shows each investigation stage with its current status:
      checkmark completed (green)  circle running (blue)  x failed (red)
      dash skipped (grey)     (pending stages not shown)

    Call this inside a Streamlit placeholder that gets updated:
        placeholder = st.empty()
        with placeholder.container():
            render_stream_progress(run_id, mode)
    """
    stages = build_progress_summary(run_id, mode)
    active_stages = [s for s in stages if s["status"] != "pending"]
    if not active_stages:
        return

    html = ['<div style="display:flex;flex-wrap:wrap;gap:4px;margin:8px 0;">']
    for s in active_stages:
        status = s["status"]
        label  = s["label"]
        emoji  = s["emoji"]
        if status == "completed":
            bg, fg, icon = "#1e8e3e22", "#1e8e3e", "\u2713"
        elif status == "started":
            bg, fg, icon = "#1a73e822", "#1a73e8", "\u25c9"
        elif status == "failed":
            bg, fg, icon = "#dc354522", "#dc3545", "\u2717"
        elif status == "skipped":
            bg, fg, icon = "#33333322", "#666", "\u2014"
        else:
            continue

        tooltip = (s.get("message") or "").replace("'", "")
        html.append(
            f"<span title='{tooltip}' style='background:{bg};color:{fg};"
            f"border:1px solid {fg};padding:3px 9px;border-radius:10px;"
            f"font-size:0.72em;white-space:nowrap;cursor:default;'>"
            f"{icon} {emoji} {label}</span>"
        )
    html.append("</div>")
    st.markdown("".join(html), unsafe_allow_html=True)

    # Show current running step message
    running = next((s for s in active_stages if s["status"] == "started"), None)
    if running and running.get("message"):
        st.markdown(
            f"<div style='font-size:0.78em;color:#1a73e8;margin:2px 0;'>"
            f"\u23f3 {running['message']}</div>",
            unsafe_allow_html=True,
        )


def render_mode_badge(result: dict) -> None:
    mode = (
        result.get("investigation_mode")
        or result.get("routing_mode")
        or result.get("router_classified_intent")
        or ""
    ).upper()

    label, color = _MODE_LABELS.get(mode, ("Investigation", "#6c757d"))

    # Also show service and time window inline
    parsed = result.get("parsed_input") or {}
    service = (
        result.get("canonical_service_name")
        or parsed.get("service_name")
        or result.get("active_service")
        or ""
    )
    tw = result.get("time_window") or {}
    tw_str = ""
    if tw.get("start_time") and tw.get("end_time"):
        start = tw["start_time"][11:16]  # HH:MM
        end   = tw["end_time"][11:16]
        tw_str = f" · {start}–{end} UTC"

    parts = [f"<span style='background:{color};color:#fff;padding:3px 10px;border-radius:12px;"
             f"font-size:0.75em;font-weight:600;'>{label}</span>"]
    # Show service name, or namespace if service is unknown/empty
    display_name = service if service and service not in ("", "unknown") else ""
    if not display_name:
        display_name = (
            result.get("active_namespace")
            or (result.get("parsed_input") or {}).get("namespace", "")
        )
        if display_name and display_name not in ("", "unknown"):
            display_name = f"ns:{display_name}"
    if display_name:
        parts.append(f"<span style='font-size:0.8em;color:#8b949e;margin-left:8px;'>{display_name}</span>")
    if tw_str:
        parts.append(f"<span style='font-size:0.75em;color:#6c757d;'>{tw_str}</span>")

    st.markdown(" ".join(parts), unsafe_allow_html=True)


def render_investigation_progress(events: list[dict], mode: str = "FULL_INCIDENT") -> None:
    """Show investigation steps with completion status."""
    if not events:
        return

    steps = _FULL_INCIDENT_STEPS if "INCIDENT" in mode.upper() else _DIRECT_STEPS

    # Build node → status map from events
    node_status: dict[str, str] = {}
    for ev in events:
        node = ev.get("node") or ""
        status = ev.get("status") or "pending"
        node_status[node] = status

    html = ['<div style="display:flex;flex-wrap:wrap;gap:4px;margin:8px 0;">']
    for node_key, label in steps:
        status = node_status.get(node_key, "pending")
        if status == "completed":
            bg, fg, icon = "#1e8e3e22", "#1e8e3e", "✓"
        elif status == "running":
            bg, fg, icon = "#1a73e822", "#1a73e8", "◉"
        elif status == "failed":
            bg, fg, icon = "#dc354522", "#dc3545", "✗"
        elif status == "skipped":
            bg, fg, icon = "#33333322", "#666", "—"
        else:
            continue  # skip pending steps — only show what ran

        html.append(
            f"<span style='background:{bg};color:{fg};border:1px solid {fg};"
            f"padding:3px 9px;border-radius:10px;font-size:0.72em;white-space:nowrap;'>"
            f"{icon} {label}</span>"
        )
    html.append("</div>")
    st.markdown("".join(html), unsafe_allow_html=True)


def render_full_incident_result(result: dict, view_mode: str = "engineer") -> None:
    """
    Render structured FULL_INCIDENT result sections:
    What happened / Root cause / Evidence / Timeline / Fix / Confidence / Limitations
    """
    from src.ui.view_mode_utils import should_show_section, get_content_depth
    
    final_rca = result.get("final_rca") or {}
    rca_report = result.get("rca_report") or {}
    max_items = get_content_depth(view_mode)

    # ── What happened ─────────────────────────────────────────────────────────
    what = final_rca.get("what_happened") or rca_report.get("summary") or ""
    if what:
        st.markdown("**What happened**")
        st.markdown(what)

    # ── Root cause ────────────────────────────────────────────────────────────
    root_svc = final_rca.get("root_service") or rca_report.get("root_service") or ""
    why = final_rca.get("why_it_happened") or rca_report.get("probable_root_cause") or result.get("probable_root_cause") or ""
    if why or root_svc:
        color = "#dc3545"
        label = f"Root cause{f' — {root_svc}' if root_svc else ''}"
        st.markdown(
            f"<div style='border-left:3px solid {color};padding:8px 14px;margin:10px 0;"
            f"background:{color}09;border-radius:0 6px 6px 0;'>"
            f"<div style='font-size:0.75em;color:{color};font-weight:600;margin-bottom:4px;'>{label.upper()}</div>"
            f"<div style='font-size:0.88em;'>{why or root_svc}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

    # Evidence — respect view mode
    evidence = final_rca.get("evidence") or []
    if evidence and should_show_section("evidence", view_mode):
        with st.expander(f"Evidence ({len(evidence)} items)", expanded=False):
            for ev in evidence[:max_items]:
                if isinstance(ev, dict):
                    sig = (ev.get("signal_type") or "").upper()
                    svc = ev.get("service") or ""
                    sev = ev.get("severity") or "info"
                    summary = ev.get("summary") or ""
                    sev_color = {"critical": "#dc3545", "error": "#fd7e14", "warning": "#ffc107"}.get(sev, "#6c757d")
                    st.markdown(
                        f"<div style='border-left:2px solid {sev_color};padding:4px 10px;margin:3px 0;font-size:0.8em;'>"
                        f"<b style='color:{sev_color};'>[{sig}]</b> {svc} — {summary}"
                        f"</div>",
                        unsafe_allow_html=True,
                    )

    # Timeline — respect view mode
    timeline = final_rca.get("timeline") or result.get("timeline_events") or []
    if timeline and should_show_section("timeline", view_mode):
        with st.expander(f"Timeline ({len(timeline)} events)", expanded=False):
            for item in timeline[:max_items]:
                if isinstance(item, dict):
                    ts = (item.get("timestamp") or "")[:19].replace("T", " ")
                    svc = item.get("service") or ""
                    event = item.get("event") or item.get("message") or item.get("description") or ""
                    # If event is just a raw timestamp or source tag, try alternatives
                    if _is_empty_event(event):
                        event = (
                            item.get("issue")
                            or item.get("summary")
                            or item.get("reason")
                            or item.get("signal_type", "")
                        )
                    # Still empty — use source as minimal label
                    if not event or _is_empty_event(event):
                        source = item.get("source") or "log"
                        event = f"{source} event"
                    # Strip redundant timestamps from event text
                    if ts and ts.replace(" ", "T") in event:
                        event = event.replace(item.get("timestamp", ""), "").strip(" -—")
                    sev = item.get("severity") or "info"
                    sev_icon = {"critical": "🔴", "error": "🟠", "warning": "🟡", "high": "🟠"}.get(sev, "⚪")
                    st.markdown(f"`{ts}` {sev_icon} **{svc}** — {event[:120]}")

    # ── Fix ───────────────────────────────────────────────────────────────────
    short_fix = final_rca.get("short_term_fix") or rca_report.get("short_term_fix") or ""
    long_fix  = final_rca.get("long_term_fix")  or rca_report.get("long_term_fix")  or ""
    if short_fix or long_fix:
        st.markdown("**Fix**")
        if short_fix:
            st.markdown(f"- **Short term:** {short_fix}")
        if long_fix:
            st.markdown(f"- **Long term:** {long_fix}")

    # ── Confidence ────────────────────────────────────────────────────────────
    confidence = (
        final_rca.get("confidence")
        or result.get("confidence")
        or rca_report.get("confidence_label")
        or ""
    )
    if confidence:
        conf_lower = str(confidence).lower().replace("_confidence", "").replace("_", " ")
        color = _CONFIDENCE_COLORS.get(confidence, _CONFIDENCE_COLORS.get(conf_lower, "#6c757d"))
        st.markdown(
            f"<span style='font-size:0.8em;'>Confidence: "
            f"<b style='color:{color};'>{conf_lower.upper()}</b></span>",
            unsafe_allow_html=True,
        )

    # ── Limitations ───────────────────────────────────────────────────────────
    limitations = final_rca.get("limitations") or rca_report.get("limitations") or []
    if limitations:
        with st.expander(f"Limitations ({len(limitations)})", expanded=False):
            for lim in limitations:
                st.markdown(f"- {lim}")

    # Next debug steps — only in engineer/debug
    next_steps = final_rca.get("next_debug_steps") or []
    if next_steps and should_show_section("detailed", view_mode):
        with st.expander("Next debug steps", expanded=False):
            for step in next_steps[:max_items]:
                st.markdown(f"- {step}")


def render_direct_result(result: dict, view_mode: str = "engineer") -> None:
    """
    Render structured direct-agent result sections:
    Summary / Evidence / Next checks
    """
    domain = result.get("target_domain") or result.get("router_classified_domain") or "unknown"
    finding_key = f"{domain}_findings"
    finding = result.get(finding_key) or {}

    # ── Summary / Answer ──────────────────────────────────────────────────────
    answer = result.get("direct_answer") or result.get("final_answer") or finding.get("issue") or ""
    if answer:
        st.markdown(answer)

    # ── Evidence ──────────────────────────────────────────────────────────────
    evidence = finding.get("evidence") or []
    if evidence and view_mode != "simple":
        with st.expander(f"Evidence ({len(evidence)} items)", expanded=False):
            for ev in evidence[:8]:
                if isinstance(ev, dict):
                    sig = (ev.get("signal_type") or "").upper()
                    svc = ev.get("service") or ""
                    summary = ev.get("summary") or ev.get("description") or ""
                    st.markdown(f"- **[{sig}]** {svc} — {summary[:150]}")

    # ── Next checks ───────────────────────────────────────────────────────────
    # Try from direct_answer formatter output (stored in final_markdown sections)
    sections = {}
    try:
        from src.agents.response.direct_answer import format_direct_answer
        if finding:
            parsed = result.get("parsed_input") or {}
            service = parsed.get("service_name") or result.get("active_service") or ""
            formatted = format_direct_answer(domain, finding, service=service)
            sections = formatted.get("sections") or {}
    except Exception:
        pass

    next_checks = sections.get("next_checks") or []
    if next_checks:
        st.markdown("**Next checks**")
        for check in next_checks:
            st.markdown(f"- `{check}`" if any(c in check for c in ("kubectl", "gcloud", "git")) else f"- {check}")


def render_metadata_panel(result: dict, duration_s: float | None = None) -> None:
    """
    Show investigation metadata:
    Agents used / Tools called / Time window / Stop reason / Confidence
    """
    agents = result.get("completed_nodes") or []
    tw = result.get("time_window") or {}
    stop_reason = result.get("budget_stop_reason") or ""
    confidence = result.get("confidence") or (result.get("final_rca") or {}).get("confidence") or ""
    pivot = result.get("dependency_pivot_result") or {}
    root_svc = pivot.get("root_service") or result.get("dependency_pivot_service") or ""

    lines = []

    if agents:
        agent_labels = {"gcp": "GCP", "k8s": "K8s", "code": "Code", "knowledge": "Knowledge"}
        used = [agent_labels.get(a, a) for a in agents if a in agent_labels]
        if used:
            lines.append(f"**Agents:** {', '.join(used)}")

    if tw.get("start_time"):
        start = tw["start_time"][11:16]
        end   = (tw.get("end_time") or "")[:16].split("T")[-1]
        src   = tw.get("source") or ""
        lines.append(f"**Time window:** {start}–{end} UTC ({src})")

    if root_svc and root_svc != (result.get("parsed_input") or {}).get("service_name"):
        lines.append(f"**Root service:** {root_svc} (via dependency pivot)")

    if confidence:
        conf_str = str(confidence).lower().replace("_confidence", "").replace("_", " ")
        lines.append(f"**Confidence:** {conf_str.upper()}")

    if duration_s:
        lines.append(f"**Duration:** {duration_s:.1f}s")

    if stop_reason:
        lines.append(f"**Stop reason:** {stop_reason}")

    if lines:
        st.markdown(
            "<div style='font-size:0.78em;color:#8b949e;margin:8px 0;line-height:1.8;'>"
            + " &nbsp;·&nbsp; ".join(lines)
            + "</div>",
            unsafe_allow_html=True,
        )


def render_debug_panel(result: dict) -> None:
    """
    Debug panel — shown only when view_mode == 'debug'.
    Shows: intent router result, budget status, ranked evidence, T0 candidate, dependency pivot.
    """
    with st.expander("Debug — Internal State", expanded=False):
        tabs = st.tabs(["Intent", "Budget", "T0", "Pivot", "Evidence"])

        with tabs[0]:
            st.markdown("**Intent Router**")
            st.json({
                "investigation_mode":      result.get("investigation_mode") or "",
                "router_classified_intent": result.get("router_classified_intent") or "",
                "router_classified_domain": result.get("router_classified_domain") or "",
                "routing_mode":            result.get("routing_mode") or "",
                "requires_live_service":   result.get("requires_live_service"),
            })

        with tabs[1]:
            st.markdown("**Budget Status**")
            budget = result.get("investigation_budget") or {}
            st.json({
                "graph_rounds":      budget.get("graph_rounds") or budget.get("current_round") or 0,
                "agent_calls":       budget.get("agent_calls") or 0,
                "exhausted":         budget.get("exhausted") or False,
                "stop_reason":       budget.get("stop_reason") or "",
                "budget_stop_early": result.get("budget_stop_early") or False,
            })

        with tabs[2]:
            st.markdown("**T0 Candidate**")
            t0 = result.get("t0_candidate") or {}
            st.json({
                "t0_service":   t0.get("t0_service") or "",
                "t0_signal":    t0.get("t0_signal") or "",
                "t0_timestamp": t0.get("t0_timestamp") or "",
                "confidence":   t0.get("confidence") or "",
                "reason":       (t0.get("reason") or "")[:200],
            })

        with tabs[3]:
            st.markdown("**Dependency Pivot**")
            pivot = result.get("dependency_pivot_result") or {}
            st.json({
                "reported_service": pivot.get("reported_service") or "",
                "root_service":     pivot.get("root_service") or "",
                "pivot_count":      pivot.get("pivot_count") or 0,
                "confidence":       pivot.get("confidence") or "",
                "causal_chain":     [
                    {"service": c.get("service"), "role": c.get("role"), "signals": c.get("signals")}
                    for c in (pivot.get("causal_chain") or [])[:5]
                ],
            })

        with tabs[4]:
            st.markdown("**Ranked Evidence (top 5)**")
            ranked = result.get("ranked_evidence") or []
            for ev in ranked[:5]:
                if isinstance(ev, dict):
                    st.markdown(
                        f"- `{ev.get('signal_type','?')}` **{ev.get('service','')}** "
                        f"score={ev.get('rank_score',0):.3f} role={ev.get('evidence_role','?')} "
                        f"— {(ev.get('summary') or ev.get('description',''))[:80]}"
                    )
def render_direct_result(result: dict, view_mode: str = "engineer") -> None:
    """
    Render structured direct-agent result sections.
    Pod inventory gets expandable sections; all other findings get summary + evidence + next checks.
    """
    domain = result.get("target_domain") or result.get("router_classified_domain") or "unknown"
    finding_key = f"{domain}_findings"
    finding = result.get(finding_key) or {}

    # Pod inventory — structured expandable rendering
    if finding.get("_query_type") == "pod_inventory":
        inv = finding.get("_pod_inventory") or {}
        _render_pod_inventory(inv, view_mode)
        return

    # Log summary — intelligence layer rendering
    if finding.get("_query_type") == "log_summary":
        ls = finding.get("_log_summary") or {}
        _render_log_summary(ls, view_mode)
        return

    # Event summary — structured event rendering
    if finding.get("_query_type") == "event_summary":
        es = finding.get("_event_summary") or {}
        _render_event_summary(es, view_mode)
        return

    # Summary / Answer
    answer = result.get("direct_answer") or result.get("final_answer") or finding.get("issue") or ""
    if answer:
        st.markdown(answer)

    # Evidence
    evidence = finding.get("evidence") or []
    if evidence and view_mode != "simple":
        with st.expander(f"Evidence ({len(evidence)} items)", expanded=False):
            for ev in evidence[:8]:
                if isinstance(ev, dict):
                    sig = (ev.get("signal_type") or "").upper()
                    svc = ev.get("service") or ""
                    summary = ev.get("summary") or ev.get("description") or ""
                    st.markdown(f"- **[{sig}]** {svc} — {summary[:150]}")

    # Next checks
    sections = {}
    try:
        from src.agents.response.direct_answer import format_direct_answer
        if finding:
            parsed = result.get("parsed_input") or {}
            service = parsed.get("service_name") or result.get("active_service") or ""
            formatted = format_direct_answer(domain, finding, service=service)
            sections = formatted.get("sections") or {}
    except Exception:
        pass

    next_checks = sections.get("next_checks") or []
    if next_checks:
        st.markdown("**Next checks**")
        for check in next_checks:
            st.markdown(f"- `{check}`" if any(c in check for c in ("kubectl", "gcloud", "git")) else f"- {check}")


def _is_empty_event(event: str) -> bool:
    """Check if a timeline event description is just a raw timestamp or source tag with no real info."""
    if not event:
        return True
    e = event.strip()
    # Just a timestamp pattern like "2026-06-29T09:01:56.878404167Z"
    if e.startswith("20") and ("T" in e or "Z" in e) and len(e) < 40:
        return True
    # Just source + severity + timestamp: "[GCP] [ERROR] 2026-06-29T..."
    import re
    if re.match(r"^\[?\w+\]?\s*\[?\w+\]?\s*\d{4}-\d{2}-\d{2}T", e):
        return True
    return False


def _render_event_summary(es: dict, view_mode: str) -> None:
    """Render K8s events with severity-based sections."""
    namespace = es.get("namespace", "")
    total     = es.get("total", 0)
    health    = es.get("health", "healthy")
    critical  = es.get("critical_events") or []
    warnings  = es.get("warning_events") or []
    info      = es.get("info_events") or []

    _health_color = {"critical": "#dc3545", "warning": "#fd7e14", "healthy": "#1e8e3e"}
    color = _health_color.get(health, "#6c757d")

    # Summary bar
    st.markdown(
        f"<div style='border-left:3px solid {color};padding:8px 14px;margin:6px 0;"
        f"background:{color}11;border-radius:0 6px 6px 0;'>"
        f"<b>Events — {namespace}</b>&nbsp;&nbsp;"
        f"<span style='font-size:0.85em;color:#8b949e;'>"
        f"Total: {total} &nbsp;·&nbsp; "
        f"<span style='color:#dc3545;'>Critical: {len(critical)}</span> &nbsp;·&nbsp; "
        f"<span style='color:#fd7e14;'>Warnings: {len(warnings)}</span> &nbsp;·&nbsp; "
        f"<span style='color:#6c757d;'>Info: {len(info)}</span>"
        f"</span></div>",
        unsafe_allow_html=True,
    )

    def _event_row(ev: dict, icon: str, color: str) -> None:
        ts     = ev.get("ts", "")[:19]
        reason = ev.get("reason", "")
        obj    = ev.get("object", "")
        msg    = ev.get("message", "")
        count  = ev.get("count", 1)
        count_str = f" ×{count}" if count > 1 else ""
        st.markdown(
            f"<div style='border-left:2px solid {color};padding:4px 10px;margin:2px 0;font-size:0.83em;'>"
            f"{icon} <b style='color:{color};'>{reason}</b>{count_str} &nbsp; "
            f"<span style='color:#8b949e;'>{obj}</span><br/>"
            f"<span style='font-size:0.9em;'>{msg}</span> "
            f"<span style='color:#6c757d;font-size:0.8em;'>{ts}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )

    # Critical events — always expanded
    if critical:
        with st.expander(f"🔴 Critical Events ({len(critical)})", expanded=True):
            for ev in critical:
                _event_row(ev, "🔴", "#dc3545")

    # Warning events — expanded if any
    if warnings:
        with st.expander(f"🟠 Warning Events ({len(warnings)})", expanded=bool(warnings)):
            for ev in warnings:
                _event_row(ev, "🟠", "#fd7e14")

    # Info events — always collapsed
    if info and view_mode != "simple":
        with st.expander(f"Info Events ({len(info)})", expanded=False):
            for ev in info:
                _event_row(ev, "⚪", "#6c757d")


def _render_log_summary(ls: dict, view_mode: str) -> None:
    """Render log intelligence summary with expandable sections."""
    from src.ui.view_mode_utils import get_content_depth
    max_items = get_content_depth(view_mode)
    pod      = ls.get("pod_name", "")
    container = ls.get("container", "")
    namespace = ls.get("namespace", "")
    total    = ls.get("total_lines", 0)
    unique   = ls.get("unique_lines", 0)
    counts   = ls.get("counts") or {}
    health   = ls.get("health", "healthy")
    findings = ls.get("findings") or []
    top_errors   = ls.get("top_errors") or []
    top_warnings = ls.get("top_warnings") or []
    formatted    = ls.get("formatted_logs") or ""
    raw_logs     = ls.get("raw_logs") or ""

    _health_color = {"critical": "#dc3545", "error": "#fd7e14", "warning": "#ffc107", "healthy": "#1e8e3e"}
    _sev_icon = {"critical": "🔴", "error": "🟠", "warning": "🟡", "warning": "🟡"}
    color = _health_color.get(health, "#6c757d")

    # ── Summary bar ──
    info_c  = counts.get("INFO", 0)
    warn_c  = counts.get("WARNING", 0)
    err_c   = counts.get("ERROR", 0) + counts.get("CRITICAL", 0)
    debug_c = counts.get("DEBUG", 0)
    st.markdown(
        f"<div style='border-left:3px solid {color};padding:8px 14px;margin:6px 0;"
        f"background:{color}11;border-radius:0 6px 6px 0;'>"
        f"<b>Logs — {pod} [{container}]</b> &nbsp; "
        f"<span style='font-size:0.8em;color:#8b949e;'>{namespace}</span><br/>"
        f"<span style='font-size:0.82em;'>"
        f"Total: {total} lines &nbsp;·&nbsp; "
        f"Unique: {unique} &nbsp;·&nbsp; "
        f"<span style='color:#1e8e3e;'>INFO: {info_c}</span> &nbsp;·&nbsp; "
        f"<span style='color:#ffc107;'>WARN: {warn_c}</span> &nbsp;·&nbsp; "
        f"<span style='color:#fd7e14;'>ERROR: {err_c}</span> &nbsp;·&nbsp; "
        f"<span style='color:#6c757d;'>DEBUG: {debug_c}</span>"
        f"</span></div>",
        unsafe_allow_html=True,
    )

    # Findings — limit by view mode
    if findings:
        with st.expander(f"Findings ({len(findings)})", expanded=True):
            for f in findings[:max_items]:
                sev_color = {"critical": "#dc3545", "error": "#fd7e14", "warning": "#ffc107"}.get(f["severity"], "#6c757d")
                icon = {"critical": "🔴", "error": "🟠", "warning": "🟡"}.get(f["severity"], "⚪")
                count_str = f" ×{f['count']}" if f["count"] > 1 else ""
                st.markdown(
                    f"<div style='border-left:2px solid {sev_color};padding:4px 10px;margin:3px 0;font-size:0.85em;'>"
                    f"{icon} <b style='color:{sev_color};'>{f['category']}</b>{count_str} — {f['message']}"
                    f"</div>",
                    unsafe_allow_html=True,
                )

    # Top Errors — limit by view mode
    if top_errors:
        with st.expander(f"Top Errors ({len(top_errors)})", expanded=bool(top_errors)):
            for e in top_errors[:max_items]:
                count_str = f" ×{e['count']}" if e["count"] > 1 else ""
                logger_str = f" [{e['logger']}]" if e.get("logger") else ""
                st.markdown(f"🔴 `{e['ts']}`{logger_str} {e['message']}{count_str}")
                if e.get("stacktrace"):
                    with st.expander("Stack trace", expanded=False):
                        st.code("\n".join(e["stacktrace"]), language="text")

    # ── Top Warnings ──
    if top_warnings and view_mode != "simple":
        with st.expander(f"Warnings ({len(top_warnings)})", expanded=False):
            for w in top_warnings:
                count_str = f" ×{w['count']}" if w["count"] > 1 else ""
                logger_str = f" [{w['logger']}]" if w.get("logger") else ""
                st.markdown(f"🟡{logger_str} {w['message']}{count_str}")

    # ── Filtered log (collapsed) ──
    if formatted and view_mode != "simple":
        with st.expander(f"Filtered log ({unique} unique lines)", expanded=False):
            st.code(formatted, language="text")

    # ── Raw logs (always collapsed) ──
    if raw_logs:
        with st.expander(f"Raw logs ({total} lines)", expanded=False):
            st.code(raw_logs[:20000] + ("\n... (truncated)" if len(raw_logs) > 20000 else ""), language="text")


def _render_pod_inventory(inv: dict, view_mode: str) -> None:
    """Render pod inventory with expandable sections — no giant text dumps."""
    namespace  = inv.get("namespace", "")
    total      = inv.get("total", 0)
    running    = inv.get("running", 0)
    succeeded  = inv.get("succeeded", 0)
    pending    = inv.get("pending", 0)
    failed     = inv.get("failed", 0)
    affected   = inv.get("affected") or []
    restarting = inv.get("restarting") or []
    full_table = inv.get("full_table") or ""
    pod_filter = inv.get("pod_filter", "summary")

    # Summary bar
    status_color = "#1e8e3e" if not affected and not failed and not pending else "#fd7e14"
    st.markdown(
        f"<div style='border-left:3px solid {status_color};padding:8px 14px;margin:6px 0;"
        f"background:{status_color}11;border-radius:0 6px 6px 0;'>"
        f"<b>Pods — {namespace}</b>&nbsp;&nbsp;"
        f"<span style='font-size:0.85em;color:#8b949e;'>"
        f"Total: {total} &nbsp;·&nbsp; "
        f"Running: {running} &nbsp;·&nbsp; "
        f"Succeeded: {succeeded} &nbsp;·&nbsp; "
        f"Pending: {pending} &nbsp;·&nbsp; "
        f"Failed: {failed} &nbsp;·&nbsp; "
        f"Affected: {len(affected)} &nbsp;·&nbsp; "
        f"Restarting: {len(restarting)}"
        f"</span></div>",
        unsafe_allow_html=True,
    )

    # Affected pods — expanded if any exist
    label = f"Affected Pods ({len(affected)})" if affected else "Affected Pods — none"
    with st.expander(label, expanded=bool(affected) or pod_filter == "unhealthy"):
        if affected:
            for p in affected:
                reason_str  = f" `{p['reason']}`" if p.get("reason") else ""
                restart_str = f" — {p['restarts']} restarts" if p["restarts"] > 0 else ""
                phase_icon  = {"Failed": "🔴", "Pending": "🟡"}.get(p["phase"], "🟠")
                st.markdown(
                    f"{phase_icon} **{p['name']}** — {p['phase']} "
                    f"ready={p['ready']}{restart_str}{reason_str}"
                )
        else:
            st.markdown("✅ No affected pods.")
        if view_mode != "simple":
            st.caption("Ask: `show pod details for <name>` · `show logs for <name>`")

    # Restarting pods — collapsed by default
    if restarting or pod_filter == "restarting":
        label = f"Restarting Pods ({len(restarting)}) — running, restarts 1–4"
        with st.expander(label, expanded=pod_filter == "restarting"):
            if restarting:
                for p in restarting:
                    st.markdown(
                        f"🟡 **{p['name']}** — {p['restarts']} restart{'s' if p['restarts'] != 1 else ''}, "
                        f"ready={p['ready']}"
                    )
            else:
                st.markdown("✅ No restarting pods.")

    # Next checks
    if view_mode != "simple":
        follow_ups = []
        if affected:
            first = affected[0]["name"]
            follow_ups += [f"`show logs for {first}`", f"`show pod details for {first}`"]
        if restarting:
            follow_ups.append("`show restarting pods`")
        follow_ups += ["`show all pods`", f"`show events in {namespace}`"]
        with st.expander("Next checks", expanded=False):
            for item in follow_ups:
                st.markdown(f"- {item}")

    # Full inventory — always collapsed
    non_succeeded = total - succeeded
    with st.expander(
        f"Full Inventory — {non_succeeded} pods  ({succeeded} Succeeded hidden)",
        expanded=pod_filter == "all",
    ):
        if full_table:
            st.code(full_table, language="text")
        else:
            st.markdown("No pod data available.")


def render_metadata_panel(result: dict, duration_s: float | None = None) -> None:
    """
    Show investigation metadata:
    Agents used / Tools called / Time window / Stop reason / Confidence
    """
    agents = result.get("completed_nodes") or []
    tw = result.get("time_window") or {}
    stop_reason = result.get("budget_stop_reason") or ""
    confidence = result.get("confidence") or (result.get("final_rca") or {}).get("confidence") or ""
    pivot = result.get("dependency_pivot_result") or {}
    root_svc = pivot.get("root_service") or result.get("dependency_pivot_service") or ""

    lines = []

    if agents:
        agent_labels = {"gcp": "GCP", "k8s": "K8s", "code": "Code", "knowledge": "Knowledge"}
        used = [agent_labels.get(a, a) for a in agents if a in agent_labels]
        if used:
            lines.append(f"**Agents:** {', '.join(used)}")

    if tw.get("start_time"):
        start = tw["start_time"][11:16]
        end   = (tw.get("end_time") or "")[:16].split("T")[-1]
        src   = tw.get("source") or ""
        lines.append(f"**Time window:** {start}–{end} UTC ({src})")

    if root_svc and root_svc != (result.get("parsed_input") or {}).get("service_name"):
        lines.append(f"**Root service:** {root_svc} (via dependency pivot)")

    if confidence:
        conf_str = str(confidence).lower().replace("_confidence", "").replace("_", " ")
        lines.append(f"**Confidence:** {conf_str.upper()}")

    if duration_s:
        lines.append(f"**Duration:** {duration_s:.1f}s")

    if stop_reason:
        lines.append(f"**Stop reason:** {stop_reason}")

    if lines:
        st.markdown(
            "<div style='font-size:0.78em;color:#8b949e;margin:8px 0;line-height:1.8;'>"
            + " &nbsp;·&nbsp; ".join(lines)
            + "</div>",
            unsafe_allow_html=True,
        )


def render_debug_panel(result: dict) -> None:
    """
    Debug panel — shown only when view_mode == 'debug'.
    Shows: intent router result, budget status, ranked evidence, T0 candidate, dependency pivot.
    """
    with st.expander("Debug — Internal State", expanded=False):
        tabs = st.tabs(["Intent", "Budget", "T0", "Pivot", "Evidence"])

        with tabs[0]:
            st.markdown("**Intent Router**")
            st.json({
                "investigation_mode":      result.get("investigation_mode") or "",
                "router_classified_intent": result.get("router_classified_intent") or "",
                "router_classified_domain": result.get("router_classified_domain") or "",
                "routing_mode":            result.get("routing_mode") or "",
                "requires_live_service":   result.get("requires_live_service"),
            })

        with tabs[1]:
            st.markdown("**Budget Status**")
            budget = result.get("investigation_budget") or {}
            st.json({
                "graph_rounds":      budget.get("graph_rounds") or budget.get("current_round") or 0,
                "agent_calls":       budget.get("agent_calls") or 0,
                "exhausted":         budget.get("exhausted") or False,
                "stop_reason":       budget.get("stop_reason") or "",
                "budget_stop_early": result.get("budget_stop_early") or False,
            })

        with tabs[2]:
            st.markdown("**T0 Candidate**")
            t0 = result.get("t0_candidate") or {}
            st.json({
                "t0_service":   t0.get("t0_service") or "",
                "t0_signal":    t0.get("t0_signal") or "",
                "t0_timestamp": t0.get("t0_timestamp") or "",
                "confidence":   t0.get("confidence") or "",
                "reason":       (t0.get("reason") or "")[:200],
            })

        with tabs[3]:
            st.markdown("**Dependency Pivot**")
            pivot = result.get("dependency_pivot_result") or {}
            st.json({
                "reported_service": pivot.get("reported_service") or "",
                "root_service":     pivot.get("root_service") or "",
                "pivot_count":      pivot.get("pivot_count") or 0,
                "confidence":       pivot.get("confidence") or "",
                "causal_chain":     [
                    {"service": c.get("service"), "role": c.get("role"), "signals": c.get("signals")}
                    for c in (pivot.get("causal_chain") or [])[:5]
                ],
            })

        with tabs[4]:
            st.markdown("**Ranked Evidence (top 5)**")
            ranked = result.get("ranked_evidence") or []
            for ev in ranked[:5]:
                if isinstance(ev, dict):
                    st.markdown(
                        f"- `{ev.get('signal_type','?')}` **{ev.get('service','')}** "
                        f"score={ev.get('rank_score',0):.3f} role={ev.get('evidence_role','?')} "
                        f"— {(ev.get('summary') or ev.get('description',''))[:80]}"
                    )


def render_pipeline_result(result: dict, view_mode: str = "engineer") -> None:
    """
    Render pipeline failure investigation result.
    Uses the pipeline_report dict from PipelineFailureReport.model_dump().
    Falls back to final_answer markdown if report is missing.
    """
    report = result.get("pipeline_report")

    if not report:
        # Fallback: just show the final_answer (already formatted markdown)
        answer = result.get("final_answer") or result.get("direct_answer") or ""
        if answer:
            st.markdown(answer)
        return

    # ── Header ────────────────────────────────────────────────────────────────
    failure_type = report.get("failure_type", "unknown")
    pipeline_id = report.get("pipeline_id", "")
    branch = report.get("branch", "")
    trigger = report.get("trigger", "")
    pipeline_url = report.get("pipeline_url", "")

    type_colors = {
        "api_assertion": "#dc3545",
        "build": "#6f42c1",
        "deploy": "#fd7e14",
        "auth": "#e85d04",
        "infra": "#6c757d",
        "timeout": "#ffc107",
        "flaky": "#20c997",
        "none": "#1e8e3e",
    }
    color = type_colors.get(failure_type, "#6c757d")

    st.markdown(
        f"<div style='border-left:4px solid {color};padding:10px 16px;margin:8px 0;"
        f"background:{color}11;border-radius:0 8px 8px 0;'>"
        f"<div style='font-size:1.1em;font-weight:600;'>🔴 Pipeline #{pipeline_id}</div>"
        f"<div style='font-size:0.82em;color:#8b949e;margin-top:4px;'>"
        f"`{branch}` · {trigger} · "
        f"<span style='color:{color};font-weight:600;'>{failure_type.upper()}</span>"
        f"</div></div>",
        unsafe_allow_html=True,
    )

    # ── Failed Jobs ───────────────────────────────────────────────────────────
    failed_jobs = report.get("failed_jobs") or []
    if failed_jobs:
        with st.expander(f"Failed Jobs ({len(failed_jobs)})", expanded=False):
            for job in failed_jobs:
                name = job.get("name", "?")
                stage = job.get("stage", "?")
                duration = job.get("duration", 0)
                st.markdown(f"- **{name}** [{stage}] — {duration:.0f}s")

    # ── Failure Summary ───────────────────────────────────────────────────────
    summary = report.get("failure_summary", "")
    if summary:
        st.markdown("**What Failed**")
        st.markdown(summary)

    # ── Root Cause ────────────────────────────────────────────────────────────
    root_cause = report.get("root_cause") or ""
    root_service = report.get("root_service") or ""
    if root_cause or root_service:
        label = f"Root Cause{f' — {root_service}' if root_service else ''}"
        st.markdown(
            f"<div style='border-left:3px solid #dc3545;padding:8px 14px;margin:10px 0;"
            f"background:#dc354509;border-radius:0 6px 6px 0;'>"
            f"<div style='font-size:0.75em;color:#dc3545;font-weight:600;margin-bottom:4px;'>{label.upper()}</div>"
            f"<div style='font-size:0.88em;'>{root_cause or root_service}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

    # ── Trace Link ────────────────────────────────────────────────────────────
    trace_url = report.get("trace_url")
    if trace_url:
        st.markdown(f"🔗 [View in GCP Trace Explorer]({trace_url})")

    # ── Regression ────────────────────────────────────────────────────────────
    was_passing = report.get("was_passing_before")
    if was_passing is not None:
        with st.expander("Regression Detection", expanded=True):
            if was_passing:
                st.markdown("✅ Pipeline **was passing** before")
                reg_commit = report.get("regression_commit")
                if reg_commit:
                    st.markdown(f"❌ Likely broken by commit `{reg_commit}`")
                last_green = report.get("last_green_pipeline")
                if last_green:
                    st.markdown(f"Last green: pipeline #{last_green}")
            else:
                st.markdown("❌ No recent successful run found for this branch")
            if report.get("is_flaky"):
                st.markdown("⚠️ This test appears **flaky** (intermittent pass/fail)")

    # ── Recommendations ───────────────────────────────────────────────────────
    recommendations = report.get("recommendations") or []
    next_steps = report.get("next_steps") or []
    if recommendations or next_steps:
        st.markdown("**Next Steps**")
        for step in (next_steps or recommendations):
            st.markdown(f"- {step}")

    # ── Evidence ──────────────────────────────────────────────────────────────
    evidence = report.get("evidence") or []
    if evidence and view_mode != "simple":
        with st.expander(f"Evidence ({len(evidence)} items)", expanded=False):
            for ev in evidence[:10]:
                if isinstance(ev, dict):
                    source = ev.get("source", "")
                    summary_text = ev.get("summary", "")
                    st.markdown(f"- **[{source}]** {summary_text[:150]}")

    # ── Confidence ────────────────────────────────────────────────────────────
    confidence = report.get("confidence", "low")
    conf_color = _CONFIDENCE_COLORS.get(confidence, "#6c757d")
    st.markdown(
        f"<div style='margin:12px 0;font-size:0.82em;'>"
        f"Confidence: <b style='color:{conf_color};'>{confidence.upper()}</b>"
        f"</div>",
        unsafe_allow_html=True,
    )

    # ── Pipeline Link ─────────────────────────────────────────────────────────
    if pipeline_url:
        st.markdown(f"🔗 [View Pipeline]({pipeline_url})")
