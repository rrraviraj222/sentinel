"""
Charts - Metric visualization for RCA investigations.
======================================================
All metric types from the validated registry profile — no hardcoded list.
Plotly if available, graceful fallback otherwise.
"""

import streamlit as st

from src.ui.state_adapter import get_structured_metrics, get_evidence

# Known-category hints — used as seeds when key matches exactly.
# Unknown keys get derived color from hash and unit from name structure.
_KNOWN_COLORS: dict[str, str] = {
    "cpu":    "#1a73e8",
    "memory": "#9c27b0",
    "latency": "#fd7e14",
    "restarts": "#e91e63",
}
_KNOWN_UNITS: dict[str, str] = {
    "cpu":    "millicores",
    "memory": "MB",
    "restarts": "count",
}

# Palette for unknown metric keys — assigned by hash so same key always same color
_COLOR_PALETTE = [
    "#00897b", "#e53935", "#fb8c00", "#43a047", "#8e24aa",
    "#1e88e5", "#f4511e", "#6d4c41", "#546e7a", "#00acc1",
]


def _metric_color(key: str) -> str:
    if key in _KNOWN_COLORS:
        return _KNOWN_COLORS[key]
    return _COLOR_PALETTE[hash(key) % len(_COLOR_PALETTE)]


def _metric_unit(key: str) -> str:
    """Infer display unit from metric key name structure."""
    if key in _KNOWN_UNITS:
        return _KNOWN_UNITS[key]
    k = key.lower()
    if "latency" in k or "duration" in k or "_ms" in k:
        return "ms"
    if "error" in k or "retry" in k or "retr" in k:
        return "req/s"
    if "active" in k or "consumer" in k or "connection" in k:
        return "count"
    if "byte" in k or "memory" in k or "mem" in k:
        return "MB"
    if "cpu" in k or "second" in k:
        return "millicores"
    if "rate" in k or "total" in k:
        return "/s"
    return ""



def render_metric_charts(state: dict):
    """Render metric charts for all available metric types."""
    structured = get_structured_metrics(state)
    metrics = _extract_all_metrics(state, structured)
    source = _get_metrics_source(state)

    # Unavailability warnings — only for keys that have a dict with available=False
    raw_sm = (state.get("raw_gcp_evidence") or {}).get("structured_metrics") or {}
    unavailable = [
        k for k, v in raw_sm.items()
        if isinstance(v, dict) and v.get("available") is False
    ]

    if not any(metrics.values()):
        st.caption("No metric data available from observability pipeline.")
        for m in unavailable:
            st.warning(f"{m.upper()} metrics unavailable — {raw_sm[m].get('reason', 'no datapoints')}")
        if source:
            st.caption(f"Metrics source: {source}")
        return

    if source:
        st.markdown(
            f"<div style='font-size:0.72em;color:#8b949e;margin-bottom:8px;'>"
            f"📊 Source: <b>{source}</b></div>",
            unsafe_allow_html=True,
        )

    for m in unavailable:
        if not metrics.get(m):
            st.warning(f"{m.upper()} metrics unavailable — {raw_sm[m].get('reason', 'no datapoints')}")

    incident_window = _get_incident_window(state)
    anomalies = _get_anomaly_markers(state)

    try:
        import plotly.graph_objects as go
        _render_plotly(metrics, incident_window, anomalies, go)
    except ImportError:
        _render_fallback(metrics, incident_window)


def _extract_all_metrics(state: dict, structured: dict | None = None) -> dict:
    """Extract metrics grouped by type from state evidence.
    Reads ALL keys from the structured metrics dict — no hardcoded type list.
    """
    if structured is None:
        structured = get_structured_metrics(state)

    metrics: dict[str, list] = {}

    # PRIMARY: structured timeseries from gcp_node — all keys dynamically
    if isinstance(structured, dict):
        for key, points in structured.items():
            if key == "source" or not isinstance(points, list):
                continue
            for point in points:
                if isinstance(point, dict) and "value" in point:
                    metrics.setdefault(key, []).append({
                        "value": _safe_float(point["value"]),
                        "label": str(point.get("timestamp", ""))[:18],
                        "timestamp": point.get("timestamp", ""),
                    })

    # FALLBACK: ranked evidence signals — match against real discovered metric names
    service_metric_names = _load_service_metric_names(state)
    for ev in get_evidence(state):
        if not isinstance(ev, dict):
            continue
        _classify_metric_event(ev, metrics, service_metric_names)

    # K8s restart / cpu / memory from pod status
    k8s = state.get("k8s_findings") or state.get("raw_k8s_evidence") or {}
    if isinstance(k8s, dict):
        for pod in (k8s.get("pods") or k8s.get("pod_status") or k8s.get("containers") or []):
            if not isinstance(pod, dict):
                continue
            if pod.get("restart_count", 0) > 0:
                metrics.setdefault("restarts", []).append({
                    "value": pod["restart_count"],
                    "label": pod.get("name", pod.get("pod", "pod")),
                    "timestamp": pod.get("timestamp", ""),
                })
            if pod.get("cpu_usage"):
                metrics.setdefault("cpu", []).append({
                    "value": _safe_float(pod["cpu_usage"]),
                    "label": pod.get("name", "pod"),
                    "timestamp": pod.get("timestamp", ""),
                })
            if pod.get("memory_usage"):
                metrics.setdefault("memory", []).append({
                    "value": _safe_float(pod["memory_usage"]),
                    "label": pod.get("name", "pod"),
                    "timestamp": pod.get("timestamp", ""),
                })

    # GCP findings — error rates, latency
    gcp = state.get("gcp_findings") or state.get("raw_gcp_evidence") or {}
    if isinstance(gcp, dict):
        for key in ("error_rates", "latency_data", "metrics"):
            for item in (gcp.get(key) or []):
                if isinstance(item, dict):
                    _classify_metric_event(item, metrics, service_metric_names)

    # Latency hotspots
    for item in (state.get("latency_hotspots") or []):
        if isinstance(item, dict):
            metrics.setdefault("latency", []).append({
                "value": _safe_float(item.get("latency_ms") or item.get("p99", 0)),
                "label": item.get("service", "service"),
                "timestamp": item.get("timestamp", ""),
            })

    return metrics


def _load_service_metric_names(state: dict) -> list[str]:
    """Load the actual discovered metric names for the current service from the map.
    These are used to match evidence text instead of hardcoded keywords.
    """
    try:
        from pathlib import Path
        import json
        map_path = Path("artifacts/metric_discovery/service_metrics_map.json")
        if not map_path.exists():
            return []
        data = json.loads(map_path.read_text(encoding="utf-8"))
        parsed = state.get("parsed_input") or {}
        service = (
            parsed.get("service_name")
            or parsed.get("k8s_name")
            or state.get("active_service")
            or ""
        )
        if not service:
            return []
        metrics = data.get("services", {}).get(service, [])
        # Also try component names
        if not metrics:
            component_resolution = state.get("component_resolution") or {}
            for comp in (component_resolution.get("components") or []):
                name = comp.get("name", "")
                found = data.get("services", {}).get(name, [])
                if found:
                    metrics = metrics + found
        return metrics
    except Exception:
        return []


def _classify_metric_event(ev: dict, metrics: dict, service_metric_names: list[str] | None = None):
    """Classify a single evidence event into a metric bucket.
    Matches against actual discovered metric names first, falls back to
    name-fragment matching so novel metrics are handled without hardcoding.
    """
    msg = (ev.get("message") or ev.get("description") or "").lower()
    src = (ev.get("source") or "").lower()
    text = f"{msg} {src}"

    # Match against real metric names from the discovery map
    if service_metric_names:
        for metric_name in service_metric_names:
            if metric_name.lower() in text:
                # Use the metric name itself as the bucket key — consistent with profile
                bucket = metric_name
                metrics.setdefault(bucket, []).append({
                    "value": _safe_float(ev.get("value") or ev.get("count") or 1),
                    "label": ev.get("timestamp") or ev.get("service") or ev.get("time", ""),
                    "timestamp": ev.get("timestamp") or ev.get("time", ""),
                    "severity": ev.get("severity", ""),
                })
                return

    # Fallback: match by fragment against metric name parts in text
    for fragment, bucket in [
        ("cpu", "cpu"), ("memory", "memory"), ("mem", "memory"),
        ("restart", "restarts"), ("latency", "latency"), ("duration", "latency"),
        ("error", "error"), ("5xx", "error"),
    ]:
        if fragment in text:
            metrics.setdefault(bucket, []).append({
                "value": _safe_float(ev.get("value") or ev.get("count") or 1),
                "label": ev.get("timestamp") or ev.get("service") or ev.get("time", ""),
                "timestamp": ev.get("timestamp") or ev.get("time", ""),
                "severity": ev.get("severity", ""),
            })
            return


def _get_metrics_source(state: dict) -> str:
    """Get metrics_source_used from state."""
    structured = state.get("metrics") or {}
    if isinstance(structured, dict) and structured.get("source"):
        return structured["source"]
    return (
        state.get("metrics_source_used")
        or (state.get("environment_context") or {}).get("metrics_source")
        or ""
    )


def _get_incident_window(state: dict) -> dict | None:
    """Extract incident time window for chart annotation."""
    time_range = state.get("active_time_range") or {}
    if isinstance(time_range, dict) and (time_range.get("start") or time_range.get("from")):
        return {
            "start": time_range.get("start") or time_range.get("from", ""),
            "end": time_range.get("end") or time_range.get("to", ""),
        }
    first_failure = state.get("first_failure_event") or {}
    if isinstance(first_failure, dict) and first_failure.get("timestamp"):
        return {"start": first_failure["timestamp"], "end": ""}
    return None


def _get_anomaly_markers(state: dict) -> list:
    """Extract anomaly points for chart markers."""
    markers = []
    for ev in state.get("escalation_points") or []:
        if isinstance(ev, dict) and ev.get("timestamp"):
            markers.append({"timestamp": ev["timestamp"], "label": ev.get("event", "anomaly")})
    first = state.get("first_failure_event") or {}
    if isinstance(first, dict) and first.get("timestamp"):
        markers.append({"timestamp": first["timestamp"], "label": "First failure"})
    return markers


def _render_plotly(metrics: dict, incident_window: dict | None, anomalies: list, go):
    """Render plotly charts per metric type — all keys from the profile."""
    cols = st.columns(2)
    col_idx = 0

    for metric_type, items in metrics.items():
        if not items:
            continue

        values = [_safe_float(i.get("value", 0)) for i in items[:30]]
        labels = [str(i.get("label") or i.get("timestamp") or f"#{j}")[:16] for j, i in enumerate(items[:30])]

        if not values:
            continue

        fig = go.Figure()
        color = _metric_color(metric_type)

        fig.add_trace(go.Bar(x=labels, y=values, marker_color=color, name=metric_type))

        for marker in anomalies:
            ts = str(marker.get("timestamp", ""))[:18]
            if ts in labels:
                fig.add_vline(x=ts, line_dash="dash", line_color="#dc3545", annotation_text="⚠")

        if incident_window and incident_window.get("start"):
            start = str(incident_window["start"])[:18]
            end = str(incident_window.get("end", ""))[:18] or (labels[-1] if labels else "")
            if start in labels:
                fig.add_vrect(
                    x0=start, x1=end,
                    fillcolor="rgba(220,53,69,0.08)", line_width=0,
                    annotation_text="incident window",
                )

        unit = _metric_unit(metric_type)
        fig.update_layout(
            title=f"{metric_type.replace('_', ' ').upper()} ({unit})" if unit else metric_type.replace('_', ' ').upper(),
            height=220,
            margin=dict(l=30, r=10, t=35, b=30),
            template="plotly_dark",
            showlegend=False,
            yaxis_title=unit,
        )

        with cols[col_idx % 2]:
            st.plotly_chart(fig, use_container_width=True)
        col_idx += 1

    if col_idx == 0:
        st.caption("Metric signals detected but no numeric values to chart.")


def _render_fallback(metrics: dict, incident_window: dict | None):
    """Text-based metric display when plotly is unavailable."""
    if incident_window:
        st.info(f"Incident window: {incident_window.get('start', '?')} → {incident_window.get('end', 'ongoing')}")

    for metric_type, items in metrics.items():
        if not items:
            continue
        unit = _metric_unit(metric_type)
        st.markdown(f"**{metric_type.replace('_', ' ').upper()}** — {len(items)} signals")
        for item in items[:5]:
            val = item.get("value", "?")
            label = item.get("label", "")
            st.markdown(f"- `{label}` → {val} {unit}")


def _safe_float(val) -> float:
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0
