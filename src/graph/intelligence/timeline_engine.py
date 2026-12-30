"""
Incident Timeline Engine
==========================
Merges logs, K8s events, deployments, traces, and metrics
into a single chronological incident timeline.

Output:
- Ordered events with severity
- Causal event linking
- Confidence scoring
- Markdown rendering
"""

from datetime import datetime, timezone
from collections import defaultdict

from src.common.logger import get_logger

logger = get_logger()


def build_incident_timeline(
    k8s_events: list[dict] = None,
    gcp_logs: list[dict] = None,
    deployments: list[dict] = None,
    trace_failures: list[dict] = None,
    metrics_anomalies: list[dict] = None,
    service: str = "unknown",
) -> list[dict]:
    """Merge all event sources into a single chronological timeline.

    Each event gets:
    - timestamp
    - event description
    - source
    - severity
    - service
    - confidence
    - causal_link (what it might have caused)
    """
    events = []

    # K8s events
    for ev in (k8s_events or []):
        events.append(_normalize_k8s_event(ev, service))

    # GCP logs
    for log in (gcp_logs or []):
        events.append(_normalize_gcp_log(log, service))

    # Deployments
    for dep in (deployments or []):
        events.append(_normalize_deployment(dep, service))

    # Trace failures
    for trace in (trace_failures or []):
        events.append(_normalize_trace_failure(trace, service))

    # Metrics anomalies
    for metric in (metrics_anomalies or []):
        events.append(_normalize_metric_anomaly(metric, service))

    # Filter out events with no timestamp
    events = [e for e in events if e.get("timestamp")]

    # Sort chronologically
    events.sort(key=lambda e: e["timestamp"])

    # Add causal links (each event might have caused the next)
    events = _add_causal_links(events)

    # Add sequence numbers
    for i, ev in enumerate(events):
        ev["sequence"] = i + 1

    logger.info(f"Built timeline with {len(events)} events for {service}")
    return events


def score_timeline_confidence(events: list[dict]) -> dict:
    """Score overall timeline confidence.

    Higher confidence = more data sources, better timestamps, clear causality.
    """
    if not events:
        return {"confidence": 0.0, "label": "none", "reasons": ["no events"]}

    scores = []
    reasons = []

    # Source diversity
    sources = set(e.get("source", "") for e in events)
    source_score = min(len(sources) / 4, 1.0)  # Max at 4 sources
    scores.append(source_score)
    if len(sources) >= 3:
        reasons.append("multi-source corroboration")

    # Event density
    density_score = min(len(events) / 10, 1.0)
    scores.append(density_score)
    if len(events) >= 5:
        reasons.append("sufficient event density")

    # Causal chain presence
    causal_count = sum(1 for e in events if e.get("causal_link"))
    causal_score = min(causal_count / 3, 1.0)
    scores.append(causal_score)
    if causal_count >= 2:
        reasons.append("causal chain detected")

    # Severity escalation pattern
    severities = [e.get("severity", "info") for e in events]
    if _has_escalation_pattern(severities):
        scores.append(0.8)
        reasons.append("severity escalation pattern")
    else:
        scores.append(0.3)

    avg_score = sum(scores) / len(scores) if scores else 0.0

    if avg_score >= 0.7:
        label = "high"
    elif avg_score >= 0.4:
        label = "medium"
    else:
        label = "low"

    return {
        "confidence": round(avg_score, 3),
        "label": label,
        "reasons": reasons,
        "event_count": len(events),
        "source_count": len(sources),
    }


def render_timeline_markdown(events: list[dict], service: str = "unknown") -> str:
    """Render timeline as markdown for RCA reports.

    Output:
    ```
    ## Incident Timeline — service-name

    | Time | Event | Source | Severity |
    |------|-------|--------|----------|
    | 18:41 | deployment started | gitlab | info |
    | 18:42 | latency increased | metrics | medium |
    ```
    """
    if not events:
        return f"## Incident Timeline — {service}\n\nNo timeline events available.\n"

    lines = [
        f"## Incident Timeline — {service}\n",
        "| # | Time | Event | Source | Severity |",
        "|---|------|-------|--------|----------|",
    ]

    for ev in events:
        ts = _format_time(ev.get("timestamp", ""))
        event = ev.get("event", "")[:80]
        source = ev.get("source", "")
        severity = ev.get("severity", "info")
        seq = ev.get("sequence", "")

        severity_icon = {
            "critical": "🔴",
            "high": "🟠",
            "medium": "🟡",
            "low": "🟢",
            "info": "⚪",
        }.get(severity, "⚪")

        lines.append(f"| {seq} | {ts} | {event} | {source} | {severity_icon} {severity} |")

    # Add causal chain summary
    causal_events = [e for e in events if e.get("causal_link")]
    if causal_events:
        lines.append("\n### Causal Chain\n")
        lines.append("```")
        for ev in causal_events:
            lines.append(f"{_format_time(ev['timestamp'])} {ev['event']}")
            lines.append(f"  ↓ likely caused: {ev['causal_link']}")
        lines.append("```")

    return "\n".join(lines)


# Normalization helpers

def _normalize_k8s_event(ev: dict, service: str) -> dict:
    """Normalize a Kubernetes event."""
    reason = ev.get("reason", "")
    message = ev.get("message", "")
    event_type = ev.get("type", "Normal")

    severity = "info"
    if event_type == "Warning":
        severity = "medium"
    if reason in ("OOMKilled", "CrashLoopBackOff", "FailedScheduling"):
        severity = "critical"
    elif reason in ("Unhealthy", "BackOff", "FailedMount"):
        severity = "high"
    elif reason in ("Pulling", "Pulled", "Created", "Started"):
        severity = "info"

    return {
        "timestamp": ev.get("timestamp") or ev.get("first_seen") or ev.get("last_seen", ""),
        "event": f"[K8s] {reason}: {message}"[:120],
        "source": "k8s",
        "severity": severity,
        "service": ev.get("service", service),
        "confidence": 0.9,
    }


def _normalize_gcp_log(log: dict, service: str) -> dict:
    """Normalize a GCP log entry."""
    severity = log.get("severity", "INFO").lower()
    message = log.get("message", "") or log.get("textPayload", "")

    severity_map = {
        "emergency": "critical",
        "critical": "critical",
        "error": "high",
        "warning": "medium",
        "info": "info",
        "debug": "info",
    }

    return {
        "timestamp": log.get("timestamp", ""),
        "event": f"[GCP] {message}"[:120],
        "source": "gcp",
        "severity": severity_map.get(severity, "info"),
        "service": log.get("service", service),
        "confidence": 0.8,
    }


def _normalize_deployment(dep: dict, service: str) -> dict:
    """Normalize a deployment event."""
    version = dep.get("version", "") or dep.get("tag", "")
    author = dep.get("author", "")

    return {
        "timestamp": dep.get("timestamp") or dep.get("deployed_at", ""),
        "event": f"[Deploy] {service} deployed v{version} by {author}"[:120],
        "source": "gitlab",
        "severity": "info",
        "service": service,
        "confidence": 1.0,
    }


def _normalize_trace_failure(trace: dict, service: str) -> dict:
    """Normalize a trace failure event."""
    upstream = trace.get("upstream_service", "")
    downstream = trace.get("downstream_service", "")
    status = trace.get("status", "error")
    latency = trace.get("latency_ms", 0)

    return {
        "timestamp": trace.get("timestamp", ""),
        "event": f"[Trace] {upstream} → {downstream} {status} ({latency}ms)"[:120],
        "source": "trace",
        "severity": "high" if "error" in str(status).lower() or "5xx" in str(status) else "medium",
        "service": downstream or service,
        "confidence": 0.85,
    }


def _normalize_metric_anomaly(metric: dict, service: str) -> dict:
    """Normalize a metrics anomaly."""
    metric_name = metric.get("metric", "")
    value = metric.get("value", "")
    threshold = metric.get("threshold", "")

    return {
        "timestamp": metric.get("timestamp", ""),
        "event": f"[Metrics] {metric_name} = {value} (threshold: {threshold})"[:120],
        "source": "metrics",
        "severity": metric.get("severity", "medium"),
        "service": metric.get("service", service),
        "confidence": 0.7,
    }


def _add_causal_links(events: list[dict]) -> list[dict]:
    """Add causal links between events.

    Rules:
    - Deployment before error → deployment might have caused error
    - Error before probe failure → error caused probe failure
    - Latency spike before timeout → latency caused timeout
    """
    for i, ev in enumerate(events):
        if i >= len(events) - 1:
            break

        next_ev = events[i + 1]
        current_sev = ev.get("severity", "info")
        next_sev = next_ev.get("severity", "info")

        # Deployment → error
        if "deploy" in ev.get("event", "").lower() and next_sev in ("high", "critical"):
            ev["causal_link"] = next_ev.get("event", "")[:60]

        # Error → probe failure
        elif current_sev in ("high", "critical") and "probe" in next_ev.get("event", "").lower():
            ev["causal_link"] = next_ev.get("event", "")[:60]

        # Latency → timeout
        elif "latency" in ev.get("event", "").lower() and "timeout" in next_ev.get("event", "").lower():
            ev["causal_link"] = next_ev.get("event", "")[:60]

    return events


def _has_escalation_pattern(severities: list[str]) -> bool:
    """Check if severities escalate over time (info → medium → high → critical)."""
    severity_order = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
    values = [severity_order.get(s, 0) for s in severities]

    # Check if there's a general upward trend
    if len(values) < 3:
        return False

    increases = sum(1 for i in range(1, len(values)) if values[i] > values[i - 1])
    return increases >= len(values) * 0.3


def _format_time(timestamp: str) -> str:
    """Format timestamp to HH:MM:SS for display."""
    if not timestamp:
        return "??:??"

    try:
        ts = timestamp.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        return dt.strftime("%H:%M:%S")
    except Exception:
        return timestamp[:8] if len(timestamp) >= 8 else timestamp
