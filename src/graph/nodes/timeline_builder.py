"""
Timeline Builder Node
======================
Merges t0 precursor data with the timeline engine
to produce a comprehensive incident timeline.

Evidence-based timeline is built via src/intelligence/timeline/builder.py.
K8s events + trace data are merged via the existing timeline_engine.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.graph.intelligence.timeline_engine import (
    build_incident_timeline,
    score_timeline_confidence,
    render_timeline_markdown,
)
from src.intelligence.timeline.builder import build as build_evidence_timeline

logger = get_logger()


@safe_node("timeline_builder", fallback={"timeline": []})
def timeline_builder_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {}) or {}
    service = parsed.get("service_name", "unknown")
    incident_window = state.get("incident_window")

    # Extract t0 precursor data
    t0_context = state.get("t0_context", {}) or {}
    t0_analysis = t0_context.get("t0_analysis", {})

    precursor_chain = t0_analysis.get("temporal_precursor_chain", [])
    precursor_events = t0_analysis.get("temporal_events", [])

    # Convert precursors to trace_failures format for timeline engine
    trace_failures = []
    for item in precursor_chain + precursor_events:
        if not isinstance(item, dict):
            continue
        trace_failures.append({
            "timestamp": item.get("timestamp", ""),
            "upstream_service": item.get("service", service),
            "downstream_service": "",
            "status": item.get("signal_type", ""),
            "latency_ms": 0,
        })

    # Extract K8s events from raw evidence if available
    raw_k8s = state.get("raw_k8s_evidence", {}) or {}
    k8s_events_raw = raw_k8s.get("events", []) or []
    # Sanitize — only keep dicts
    k8s_events = [e for e in k8s_events_raw if isinstance(e, dict)]

    # Extract trace failures from trace investigation
    trace_investigation = state.get("trace_investigation", {}) or {}
    trace_data = trace_investigation.get("trace_failures", []) or []
    trace_failures.extend(item for item in trace_data if isinstance(item, dict))

    # Build unified timeline from K8s + traces
    timeline = build_incident_timeline(
        k8s_events=k8s_events,
        trace_failures=trace_failures,
        service=service,
    )

    # Enrich timeline from ranked evidence via intelligence layer
    # build_evidence_timeline handles grouping, dedup, and clean event text
    ranked_evidence = state.get("ranked_evidence") or []
    evidence_timeline = build_evidence_timeline(ranked_evidence)
    for ev_item in evidence_timeline:
        timeline.append({
            "timestamp": ev_item["timestamp"],
            "service":   ev_item.get("service", service),
            "source":    ev_item.get("source", "evidence"),
            "severity":  ev_item.get("severity", "info"),
            "message":   ev_item.get("event", ""),
            "confidence": 0.7,
        })

    # Enrich timeline from CPU metric spikes
    structured_metrics = state.get("metrics") or {}
    cpu_limit_mc = 5000  # default spike threshold
    for point in structured_metrics.get("cpu", []):
        if isinstance(point, dict) and float(point.get("value", 0) or 0) > cpu_limit_mc:
            timeline.append({
                "timestamp": point.get("timestamp", ""),
                "service": service,
                "source": "metrics",
                "severity": "high",
                "message": f"CPU spike: {point['value']} millicores",
                "confidence": 0.8,
            })

    # Sort all events chronologically
    timeline = sorted(
        [e for e in timeline if isinstance(e, dict) and e.get("timestamp")],
        key=lambda x: x.get("timestamp", ""),
    )

    # Score confidence
    confidence = score_timeline_confidence(timeline)

    # Render markdown for final RCA
    markdown = render_timeline_markdown(timeline, service)

    logger.info(
        f"Timeline: {len(timeline)} events, "
        f"confidence={confidence['label']}"
    )

    # Build structured timeline_events for UI
    timeline_events = []
    incident_window_obj = incident_window

    for event in timeline:
        if not isinstance(event, dict):
            continue

        ts = event.get("timestamp") or event.get("time", "")
        svc = event.get("service") or event.get("upstream_service") or service
        source = event.get("source", "k8s")
        severity = event.get("severity") or event.get("signal_type", "info")
        message = (
            event.get("message")
            or event.get("description")
            or event.get("event")
            or event.get("issue")
            or event.get("suspected_root_cause")
            or event.get("reason")
            or event.get("status", "")
        )
        # If message is still empty, try to build from signal/summary fields
        if not message or message == ts:
            signal = event.get("signal_type") or event.get("signal") or ""
            summary = event.get("summary") or ""
            if summary:
                message = f"[{signal.upper()}] {summary}" if signal and signal != "unknown" else summary
            elif signal and signal != "unknown":
                message = f"{svc}: {signal}"
        conf = event.get("confidence", 0.5)

        # Classify source
        raw_source = str(source).lower()
        if any(k in raw_source for k in ("trace", "span")):
            norm_source = "trace"
        elif any(k in raw_source for k in ("metric", "cpu", "memory", "latency")):
            norm_source = "metrics"
        elif any(k in raw_source for k in ("log", "gcp")):
            norm_source = "logs"
        elif any(k in raw_source for k in ("k8s", "kube", "pod", "event")):
            norm_source = "k8s"
        elif any(k in raw_source for k in ("code", "deploy", "git")):
            norm_source = "code"
        else:
            norm_source = "k8s"

        # Classify severity
        raw_sev = str(severity).lower()
        if any(k in raw_sev for k in ("critical", "fatal", "oom", "crash")):
            norm_sev = "critical"
        elif any(k in raw_sev for k in ("high", "error", "fail", "5xx")):
            norm_sev = "high"
        elif any(k in raw_sev for k in ("warning", "warn", "probe", "restart")):
            norm_sev = "warning"
        else:
            norm_sev = "info"

        timeline_events.append({
            "timestamp": ts,
            "service": svc,
            "source": norm_source,
            "severity": norm_sev,
            "message": str(message)[:200],
            "confidence": float(conf) if isinstance(conf, (int, float)) else 0.5,
        })

    # Sort chronologically
    timeline_events.sort(key=lambda x: x.get("timestamp") or "")

    return {
        "timeline": timeline,
        "timeline_events": timeline_events,
        "timeline_markdown": markdown,
        "timeline_confidence": confidence,
        "incident_window": incident_window,
    }
