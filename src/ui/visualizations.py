"""
Visualizations - Visual investigation components for RCA UI.
=============================================================
Timeline, metric charts, trace waterfall, dependency/blast radius graphs.
All components handle missing/malformed data gracefully.
"""

import streamlit as st
import streamlit.components.v1 as st_components

from src.ui.charts import render_metric_charts  # noqa: F401
from src.ui.graphs import render_blast_radius, render_dependency_graph  # noqa: F401
from src.ui.state_adapter import (
    get_timeline,
    get_trace_data,
    get_structured_metrics,
)

# ── Severity color map ──

_SEV_COLORS = {
    "critical": "#dc3545",
    "high": "#fd7e14",
    "medium": "#ffc107",
    "low": "#0d6efd",
    "info": "#6c757d",
}

_SOURCE_ICONS = {
    "k8s": "☸️",
    "kubernetes": "☸️",
    "gcp": "☁️",
    "code": "💻",
    "metrics": "📊",
    "trace": "🔗",
    "knowledge": "📚",
}


# ============================================================
# 1. INCIDENT TIMELINE
# ============================================================

def render_visual_timeline(state: dict):
    """Render vertical timeline with severity colors, confidence, and grouped duplicates."""
    timeline = get_timeline(state)
    if not timeline:
        st.caption("No timeline events available.")
        return

    events = _normalize_timeline(timeline)
    if not events:
        st.caption("No parseable timeline events.")
        return

    grouped = _group_events(events)

    for group in grouped[:30]:
        event = group[0]
        count = len(group)
        sev = event.get("severity", "info").lower()
        color = _SEV_COLORS.get(sev, "#6c757d")
        source = event.get("source", "").lower()
        icon = _SOURCE_ICONS.get(source, "•")
        ts = event.get("timestamp", "")
        service = event.get("service", "")
        message = event.get("message") or event.get("description") or event.get("event", "")
        confidence = event.get("confidence", "")

        count_badge = (
            f" <span style='background:#555;color:#fff;padding:1px 6px;"
            f"border-radius:8px;font-size:0.65em;'>×{count}</span>"
            if count > 1 else ""
        )
        conf_badge = (
            f" <span style='background:#1a73e8;color:#fff;padding:1px 5px;"
            f"border-radius:4px;font-size:0.6em;'>{confidence}</span>"
            if confidence else ""
        )

        st.markdown(
            f"<div style='border-left:3px solid {color};padding:4px 12px;margin:4px 0;'>"
            f"<span style='color:{color};font-weight:bold;font-size:0.8em;'>{sev.upper()}</span> "
            f"<code style='font-size:0.75em;'>{ts}</code> "
            f"{icon} <b>{service}</b>{count_badge}{conf_badge}"
            f"<div style='font-size:0.82em;color:#ccc;margin-top:2px;'>{message[:120]}</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

        if count > 1 or len(str(event)) > 150:
            with st.expander(f"Details ({count} event{'s' if count > 1 else ''})", expanded=False):
                for ev in group[:10]:
                    st.json(ev)


def _normalize_timeline(timeline: list) -> list:
    """Normalize timeline events to consistent format."""
    events = []
    for item in timeline:
        if isinstance(item, dict):
            events.append({
                "timestamp": item.get("timestamp") or item.get("time") or item.get("ts", ""),
                "service": item.get("service") or item.get("service_name", ""),
                "severity": item.get("severity") or item.get("level", "info"),
                "source": item.get("source") or item.get("agent", ""),
                "message": item.get("message") or item.get("description") or item.get("event", str(item)),
                "confidence": item.get("confidence", ""),
                "_raw": item,
            })
        elif isinstance(item, str):
            events.append({
                "timestamp": "",
                "service": "",
                "severity": "info",
                "source": "",
                "message": item,
                "confidence": "",
                "_raw": item,
            })
    events.sort(key=lambda e: e.get("timestamp", ""))
    return events


def _group_events(events: list) -> list:
    """Group duplicate/similar events."""
    groups = []
    seen_msgs = {}
    for ev in events:
        key = (ev.get("service", ""), ev.get("message", "")[:60])
        if key in seen_msgs:
            seen_msgs[key].append(ev)
        else:
            seen_msgs[key] = [ev]
            groups.append(seen_msgs[key])
    return groups


# ============================================================
# 5. TRACE WATERFALL VIEW
# ============================================================

def render_trace_waterfall(state: dict):
    """Render trace span waterfall: service | operation | duration | status."""
    traces = get_trace_data(state)
    critical_path = state.get("critical_path") or []
    latency_hotspots = state.get("latency_hotspots") or []

    spans = _extract_spans(traces, critical_path, latency_hotspots)
    if not spans:
        st.caption("No distributed traces available.")
        return

    st.markdown(
        "<div style='font-size:0.72em;color:#8b949e;margin-bottom:8px;'>"
        "Service &nbsp;|&nbsp; Operation &nbsp;|&nbsp; Duration &nbsp;|&nbsp; Status</div>",
        unsafe_allow_html=True,
    )

    max_duration = max((s.get("duration_ms", 1) for s in spans), default=1)

    for span in spans[:25]:
        service = span.get("service", "unknown")
        operation = span.get("operation", "")
        duration = span.get("duration_ms", 0)
        status = span.get("status", "ok")
        depth = span.get("depth", 0)

        bar_pct = min((duration / max_duration) * 100, 100) if max_duration > 0 else 5
        bar_color = (
            "#dc3545" if status == "error"
            else "#fd7e14" if duration > max_duration * 0.7
            else "#52c41a"
        )
        status_icon = "❌" if status == "error" else "🐢" if status == "slow" else "✓"
        indent = "&nbsp;" * (depth * 4)
        op_label = f" <span style='color:#8b949e;font-size:0.75em;'>{operation}</span>" if operation else ""

        st.markdown(
            f"<div style='margin:2px 0;font-size:0.8em;'>"
            f"{indent}<b>{service}</b>{op_label} "
            f"<span style='color:#aaa;'>{duration:.0f}ms</span> {status_icon}"
            f"<div style='background:#333;border-radius:3px;height:10px;width:100%;margin-top:2px;'>"
            f"<div style='background:{bar_color};height:10px;border-radius:3px;width:{bar_pct}%;'></div>"
            f"</div></div>",
            unsafe_allow_html=True,
        )

        if span.get("_raw"):
            with st.expander(f"{service} span details", expanded=False):
                st.json(span["_raw"])


def _extract_spans(traces: list, critical_path: list, hotspots: list) -> list:
    """Extract and normalize span data from various trace sources."""
    spans = []

    for item in traces[:20]:
        if isinstance(item, dict):
            spans.append({
                "service": item.get("service") or item.get("service_name", "unknown"),
                "operation": item.get("operation") or item.get("method", ""),
                "duration_ms": _safe_float(item.get("duration_ms") or item.get("latency") or item.get("duration", 0)),
                "status": "error" if item.get("error") or (item.get("status_code") or 0) >= 400 else "ok",
                "depth": item.get("depth", 0),
                "_raw": item,
            })

    for i, item in enumerate(critical_path[:15]):
        if isinstance(item, dict) and item.get("service"):
            spans.append({
                "service": item["service"],
                "operation": item.get("operation", ""),
                "duration_ms": _safe_float(item.get("duration_ms") or item.get("latency", 0)),
                "status": "error" if item.get("error") else "ok",
                "depth": i,
                "_raw": item,
            })

    for item in hotspots[:10]:
        if isinstance(item, dict) and item.get("service"):
            spans.append({
                "service": item["service"],
                "operation": item.get("operation", ""),
                "duration_ms": _safe_float(item.get("latency_ms") or item.get("p99", 0)),
                "status": "slow",
                "depth": 0,
                "_raw": item,
            })

    # Deduplicate by service
    seen = set()
    unique = []
    for s in spans:
        key = s["service"]
        if key not in seen:
            seen.add(key)
            unique.append(s)

    unique.sort(key=lambda s: s["duration_ms"], reverse=True)
    return unique


def _safe_float(val) -> float:
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0


# ============================================================
# LIVE STATUS (legacy compat)
# ============================================================

def render_live_status(state: dict, duration_s: float | None = None):
    """Render live investigation status cards."""
    completed = state.get("completed_nodes") or []
    all_possible = [
        "parse_input", "environment_context", "entity_resolution",
        "gcp", "k8s", "code", "knowledge", "evidence_ranking",
        "timeline", "causal_scoring", "reflection", "final_rca",
    ]

    done = [n for n in all_possible if n in completed]
    failed = [
        n for n in done
        if isinstance(state.get(f"{n}_findings"), dict) and state.get(f"{n}_findings", {}).get("error")
    ]
    skipped = [n for n in all_possible if n not in completed]

    cols = st.columns(4)
    with cols[0]:
        st.metric("✓ Completed", len(done))
    with cols[1]:
        st.metric("✗ Failed", len(failed))
    with cols[2]:
        st.metric("— Skipped", len(skipped))
    with cols[3]:
        conf = state.get("weighted_confidence_score")
        st.metric("🎯 Confidence", f"{conf:.0%}" if isinstance(conf, float) and conf <= 1 else str(conf or "—"))

    if duration_s:
        st.caption(f"Investigation completed in {duration_s:.1f}s")


# ============================================================
# INVESTIGATION HEADER (legacy compat)
# ============================================================

def render_investigation_header(state: dict, duration_s: float | None = None):
    """Top summary card with incident metadata."""
    rca = state.get("rca_report") or {}
    parsed = state.get("parsed_input") or {}

    title = (
        rca.get("incident_title") or rca.get("title")
        or parsed.get("summary")
        or state.get("raw_input", "Investigation")[:60]
    )
    severity = rca.get("severity") or parsed.get("severity") or "unknown"
    sev_color = _SEV_COLORS.get(str(severity).lower(), "#6c757d")
    confidence = state.get("weighted_confidence_score")
    conf_display = f"{confidence:.0%}" if isinstance(confidence, float) and confidence <= 1 else str(confidence or "—")
    dur_display = f"{duration_s:.1f}s" if duration_s else "—"

    st.markdown(
        f"<div style='background:#f6f8fa;border:1px solid #d0d7de;border-radius:8px;padding:14px 18px;margin-bottom:12px;'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;'>"
        f"<div style='font-size:1em;font-weight:600;color:#1f2328;'>{title}</div>"
        f"<div style='display:flex;gap:12px;align-items:center;'>"
        f"<span style='background:{sev_color};color:#fff;padding:3px 10px;border-radius:4px;"
        f"font-size:0.72em;font-weight:600;'>{str(severity).upper()}</span>"
        f"<span style='font-size:0.8em;color:#656d76;'>🎯 {conf_display}</span>"
        f"<span style='font-size:0.8em;color:#656d76;'>⏱ {dur_display}</span>"
        f"</div></div></div>",
        unsafe_allow_html=True,
    )
