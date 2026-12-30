"""
Unified Agent Response Renderer
================================
Single entry point for rendering any AgentResponse.

Usage:
    from src.ui.response_renderer import render_agent_response
    render_agent_response(result, view_mode)

Dispatches to query-type-specific layout functions.
All layout functions live here — no duplicated rendering logic elsewhere.

Query-type → layout mapping:
    pods         → _render_pods
    logs         → _render_logs  (delegates to _render_log_summary)
    events       → _render_events
    hpa          → _render_table
    deployments  → _render_table
    metrics      → _render_metrics
    trace        → _render_trace
    code         → _render_code
    knowledge    → _render_knowledge
    rca          → _render_rca  (delegates to existing render_full_incident_result)
    investigation→ _render_investigation
    *            → _render_generic
"""
from __future__ import annotations

import streamlit as st

# ── Confidence colours ────────────────────────────────────────────────────────

_CONF_COLOR = {
    "high":   "#1e8e3e",
    "medium": "#fd7e14",
    "low":    "#dc3545",
}

_SEV_COLOR = {
    "critical": "#dc3545",
    "error":    "#fd7e14",
    "warning":  "#ffc107",
    "info":     "#1a73e8",
}

_SEV_ICON = {
    "critical": "🔴",
    "error":    "🟠",
    "warning":  "🟡",
    "info":     "🔵",
}


# ── Public entry point ────────────────────────────────────────────────────────

def render_agent_response(result: dict, view_mode: str = "engineer") -> None:
    """
    Render any agent result dict using query-type-aware layout.

    Accepts either:
    - A full AgentResponse.to_dict() (has 'query_type' at top level)
    - A legacy k8s_findings / gcp_findings dict (has '_query_type' inside finding)
    """
    # Normalise: extract query_type and payload
    query_type = result.get("query_type") or ""
    payload    = result.get("payload") or {}

    # Legacy path: finding stored inside k8s_findings / gcp_findings
    if not query_type:
        domain = result.get("agent") or result.get("target_domain") or ""
        finding_key = f"{domain}_findings" if domain else ""
        finding = result.get(finding_key) or {}
        inner_type = finding.get("_query_type") or "investigation"
        if inner_type == "pod_inventory":
            query_type = "pods"
            payload = finding.get("_pod_inventory") or {}
        elif inner_type == "log_summary":
            query_type = "logs"
            payload = finding.get("_log_summary") or {}
        elif inner_type == "event_summary":
            query_type = "events"
            payload = finding.get("_event_summary") or {}
        elif inner_type in ("metrics", "gcp_direct", "code_direct", "knowledge_direct"):
            # All lightweight direct findings use the generic structured renderer
            query_type = "structured_direct"
            payload_key = "_metrics_summary" if inner_type == "metrics" else f"_{inner_type}"
            payload = finding.get(payload_key) or {}
        elif inner_type == "agentic":
            query_type = "agentic"
            payload = finding.get("_agentic_result") or {}
        elif inner_type == "inventory":
            # plain table (deployments, services, nodes, hpa)
            query_type = "table"
        else:
            query_type = inner_type or "investigation"

    _DISPATCH = {
        "pods":             _render_pods,
        "logs":             _render_logs,
        "events":           _render_events,
        "hpa":              _render_table,
        "deployments":      _render_table,
        "table":            _render_table,
        "metrics":          _render_structured_direct,
        "structured_direct":_render_structured_direct,
        "agentic":          _render_agentic,
        "trace":            _render_trace,
        "code":             _render_code,
        "knowledge":        _render_knowledge,
        "rca":              _render_rca,
    }

    renderer = _DISPATCH.get(query_type, _render_generic)
    renderer(result, payload, view_mode)


# ── Pods ──────────────────────────────────────────────────────────────────────

def _render_pods(result: dict, payload: dict, view_mode: str) -> None:
    from src.ui.result_renderer import _render_pod_inventory
    _render_pod_inventory(payload, view_mode)
    _render_next_checks(result.get("next_checks") or [], view_mode)


# ── Logs ──────────────────────────────────────────────────────────────────────

def _render_logs(result: dict, payload: dict, view_mode: str) -> None:
    from src.ui.result_renderer import _render_log_summary
    _render_log_summary(payload, view_mode)
    _render_next_checks(result.get("next_checks") or [], view_mode)


# ── Events ────────────────────────────────────────────────────────────────────

def _render_events(result: dict, payload: dict, view_mode: str) -> None:
    from src.ui.result_renderer import _render_event_summary
    # payload is already the _event_summary dict (set in render_agent_response)
    if payload:
        _render_event_summary(payload, view_mode)
        return
    # Fallback: check finding directly
    domain = result.get("agent") or result.get("target_domain") or "k8s"
    finding = result.get(f"{domain}_findings") or {}
    es = finding.get("_event_summary") or {}
    if es:
        _render_event_summary(es, view_mode)
        return
    summary = result.get("summary") or result.get("direct_answer") or ""
    if summary:
        st.markdown(summary)


# ── Generic table (HPA, deployments) ─────────────────────────────────────────

def _render_table(result: dict, payload: dict, view_mode: str) -> None:
    summary = (
        result.get("direct_answer")
        or result.get("final_answer")
        or result.get("summary")
        or ""
    )
    if not summary:
        # Try finding summary from domain findings
        domain = result.get("target_domain") or ""
        finding = result.get(f"{domain}_findings") or {}
        summary = finding.get("summary") or finding.get("issue") or ""
    if summary:
        st.code(summary, language="text")
    _render_sections(result.get("sections") or [], view_mode)


# ── Metrics ───────────────────────────────────────────────────────────────────

def _render_structured_direct(result: dict, payload: dict, view_mode: str) -> None:
    """Generic renderer for all lightweight direct findings (metrics, gcp, code, knowledge).
    Payload has: summary, sections[], next_checks[]
    """
    summary = payload.get("summary") or result.get("summary") or result.get("direct_answer") or ""
    sections = payload.get("sections") or []
    next_checks = payload.get("next_checks") or result.get("next_checks") or []
    confidence = result.get("confidence") or "medium"
    color = _CONF_COLOR.get(confidence, "#6c757d")

    if summary:
        st.markdown(
            f"<div style='border-left:3px solid {color};padding:8px 14px;margin:6px 0;"
            f"background:{color}11;border-radius:0 6px 6px 0;'>{summary}</div>",
            unsafe_allow_html=True,
        )

    _render_sections(sections, view_mode)
    _render_next_checks(next_checks, view_mode)


def _render_metrics(result: dict, payload: dict, view_mode: str) -> None:
    summary = result.get("summary") or ""
    confidence = result.get("confidence") or "medium"
    color = _CONF_COLOR.get(confidence, "#6c757d")

    if summary:
        st.markdown(
            f"<div style='border-left:3px solid {color};padding:8px 14px;margin:6px 0;"
            f"background:{color}11;border-radius:0 6px 6px 0;'>{summary}</div>",
            unsafe_allow_html=True,
        )

    sections = result.get("sections") or []
    for sec in sections:
        _render_section(sec, view_mode)

    _render_next_checks(result.get("next_checks") or [], view_mode)


# ── Trace ─────────────────────────────────────────────────────────────────────

def _render_trace(result: dict, payload: dict, view_mode: str) -> None:
    summary = result.get("summary") or ""
    if summary:
        st.markdown(f"**Trace Summary:** {summary}")
    _render_sections(result.get("sections") or [], view_mode)
    _render_next_checks(result.get("next_checks") or [], view_mode)


# ── Code ──────────────────────────────────────────────────────────────────────

def _render_code(result: dict, payload: dict, view_mode: str) -> None:
    summary = result.get("summary") or ""
    if summary:
        st.markdown(summary)
    _render_sections(result.get("sections") or [], view_mode)
    _render_evidence(result.get("evidence") or [], view_mode)
    _render_next_checks(result.get("next_checks") or [], view_mode)


# ── Knowledge ─────────────────────────────────────────────────────────────────

def _render_knowledge(result: dict, payload: dict, view_mode: str) -> None:
    summary = result.get("summary") or ""
    if summary:
        st.markdown(summary)
    _render_sections(result.get("sections") or [], view_mode)
    _render_next_checks(result.get("next_checks") or [], view_mode)


# ── RCA ───────────────────────────────────────────────────────────────────────

def _render_rca(result: dict, payload: dict, view_mode: str) -> None:
    from src.ui.result_renderer import render_full_incident_result
    render_full_incident_result(result, view_mode)


# ── Agentic (subagent results) ────────────────────────────────────────────────

def _render_agentic(result: dict, payload: dict, view_mode: str) -> None:
    """Render agentic subagent results. Answer is in payload['answer'] or result['direct_answer']."""
    answer = (
        payload.get("answer")
        or result.get("direct_answer")
        or result.get("final_answer")
        or ""
    )
    if answer:
        st.markdown(answer)
    else:
        # Fallback: check finding summary
        domain = result.get("target_domain") or ""
        finding = result.get(f"{domain}_findings") or {}
        summary = finding.get("summary") or ""
        if summary:
            st.markdown(summary)

    # Show tools used in debug/engineer mode
    tools_called = payload.get("tools_called") or []
    if tools_called and view_mode == "debug":
        with st.expander(f"Tools used ({len(tools_called)})", expanded=False):
            for t in tools_called:
                st.markdown(f"- `{t}`")


# ── Generic investigation ─────────────────────────────────────────────────────

def _render_generic(result: dict, payload: dict, view_mode: str) -> None:
    answer = result.get("summary") or result.get("direct_answer") or result.get("final_answer") or ""
    if answer:
        # Guard: if answer is a dict (e.g. escalation result), extract the readable summary
        if isinstance(answer, dict):
            reason = answer.get("reason", {})
            if isinstance(reason, dict) and reason.get("summary"):
                st.markdown(f"### 🔍 {answer.get('message', 'Investigation Result')}")
                st.markdown(reason["summary"])
                root_cause = reason.get("probable_root_cause", "")
                if root_cause:
                    st.markdown(f"**Root Cause:** {root_cause}")
                impact = reason.get("customer_impact", "")
                if impact:
                    st.markdown(f"**Customer Impact:** {impact}")
                recommendations = reason.get("recommendations", [])
                if recommendations:
                    st.markdown("**Recommendations:**")
                    for rec in recommendations[:5]:
                        if isinstance(rec, dict):
                            st.markdown(f"- **{rec.get('priority', '').upper()}** {rec.get('action', '')}")
                        else:
                            st.markdown(f"- {rec}")
            else:
                # Other dict format — extract any readable text
                text = answer.get("summary") or answer.get("message") or ""
                st.markdown(text if text else "Investigation completed.")
        else:
            st.markdown(str(answer))
    _render_sections(result.get("sections") or [], view_mode)
    _render_evidence(result.get("evidence") or [], view_mode)
    _render_next_checks(result.get("next_checks") or [], view_mode)


# ── Shared section renderers ──────────────────────────────────────────────────

def _render_sections(sections: list, view_mode: str) -> None:
    for sec in sections:
        if isinstance(sec, dict):
            _render_section(sec, view_mode)


def _render_section(sec: dict, view_mode: str) -> None:
    title    = sec.get("title") or ""
    stype    = sec.get("type") or "summary"
    content  = sec.get("content") or ""
    collapsed = sec.get("collapsed", True)
    severity = sec.get("severity") or ""

    if not content:
        return

    if stype == "raw":
        with st.expander(title or "Raw", expanded=not collapsed):
            st.code(str(content)[:20000], language="text")
        return

    if stype in ("findings", "errors", "warnings"):
        color = _SEV_COLOR.get(severity or ("error" if stype == "errors" else "warning"), "#6c757d")
        icon  = _SEV_ICON.get(severity or ("error" if stype == "errors" else "warning"), "⚪")
        with st.expander(title or stype.title(), expanded=not collapsed):
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict):
                        msg   = item.get("message") or str(item)
                        count = item.get("count", 1)
                        count_str = f" ×{count}" if count > 1 else ""
                        st.markdown(
                            f"<div style='border-left:2px solid {color};padding:3px 8px;margin:2px 0;font-size:0.85em;'>"
                            f"{icon} {msg}{count_str}</div>",
                            unsafe_allow_html=True,
                        )
                    else:
                        st.markdown(f"{icon} {item}")
            else:
                st.markdown(str(content))
        return

    if stype == "actions":
        with st.expander(title or "Next Checks", expanded=not collapsed):
            items = content if isinstance(content, list) else [content]
            for item in items:
                st.markdown(f"- {item}")
        return

    if stype in ("code", "diff"):
        with st.expander(title or stype.title(), expanded=not collapsed):
            st.code(str(content), language="diff" if stype == "diff" else "python")
        return

    if stype == "table":
        with st.expander(title or "Table", expanded=not collapsed):
            st.code(str(content), language="text")
        return

    # Default: summary / metrics / timeline / inventory
    with st.expander(title or stype.title(), expanded=not collapsed):
        if isinstance(content, list):
            for item in content:
                st.markdown(f"- {item}" if isinstance(item, str) else str(item))
        else:
            st.markdown(str(content))


def _render_evidence(evidence: list, view_mode: str) -> None:
    if not evidence or view_mode == "simple":
        return
    with st.expander(f"Evidence ({len(evidence)} items)", expanded=False):
        for ev in evidence[:8]:
            if isinstance(ev, dict):
                sig = (ev.get("signal_type") or "").upper()
                svc = ev.get("service") or ""
                summary = ev.get("summary") or ev.get("description") or ""
                st.markdown(f"- **[{sig}]** {svc} — {summary[:150]}")


def _render_next_checks(checks: list, view_mode: str) -> None:
    if not checks or view_mode == "simple":
        return
    with st.expander("Next checks", expanded=False):
        for check in checks:
            is_cmd = any(c in check for c in ("kubectl", "gcloud", "git", "`"))
            st.markdown(f"- {check}" if is_cmd else f"- {check}")
