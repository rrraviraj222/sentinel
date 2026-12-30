"""
Production Incident Timeline Builder
======================================
Reconstructs incident chronology from multi-source evidence.
Deduplicates, infers causality, detects escalation patterns.

Inputs: logs, K8s events, deployments, traces, metrics, causal findings, blast radius
Outputs: structured timeline, first failure, cascading sequence, escalation points
"""

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import md5

from src.common.logger import get_logger

logger = get_logger()

SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


# Main Entry Point


def build_production_timeline(state: dict) -> dict:
    """Build complete incident timeline from investigation state.

    Returns:
        {
            "incident_timeline": [...],
            "first_failure_event": {...},
            "cascading_sequence": [...],
            "escalation_points": [...],
            "timeline_markdown": str,
            "timeline_confidence": {...},
        }
    """
    parsed = state.get("parsed_input", {}) or {}
    service = parsed.get("service_name", "unknown")

    # Step 1: Collect events from all sources

    raw_events = []
    source_counts = {"metrics": 0, "logs": 0, "k8s": 0, "traces": 0, "deployments": 0}

    # K8s events
    raw_k8s = state.get("raw_k8s_evidence", {}) or {}
    k8s_evs = _extract_k8s_events(raw_k8s, service)
    raw_events.extend(k8s_evs)
    source_counts["k8s"] += len(k8s_evs)

    # GCP logs — from raw_gcp_evidence AND gcp_findings signals
    raw_gcp = state.get("raw_gcp_evidence", {}) or {}
    gcp_evs = _extract_gcp_events(raw_gcp, service)
    raw_events.extend(gcp_evs)
    source_counts["logs"] += len(gcp_evs)

    # GCP findings signals (structured evidence items)
    gcp_findings = state.get("gcp_findings") or {}
    for signal in (gcp_findings.get("signals") or gcp_findings.get("details") or []):
        if isinstance(signal, dict) and signal.get("timestamp"):
            raw_events.append({
                "timestamp": signal["timestamp"],
                "event": f"[GCP] {signal.get('signal', signal.get('description', ''))[:100]}",
                "source": "gcp",
                "service": signal.get("service", service),
                "severity": signal.get("severity", "medium"),
                "event_type": "gcp_signal",
                "confidence": 0.8,
            })
            source_counts["logs"] += 1

    # Metrics spikes — CPU/memory/restart anomalies
    structured_metrics = state.get("metrics") or {}
    metric_evs = _extract_metric_spike_events(structured_metrics, service)
    raw_events.extend(metric_evs)
    source_counts["metrics"] += len(metric_evs)

    # Runtime trace edges
    trace_edges = state.get("runtime_trace_edges", []) or []
    trace_evs = _extract_trace_events(trace_edges, service)
    raw_events.extend(trace_evs)
    source_counts["traces"] += len(trace_evs)

    # trace_data (structured spans from gcp_node)
    trace_data = state.get("trace_data") or []
    for span in trace_data:
        if isinstance(span, dict) and span.get("start_time") and span.get("status") == "error":
            raw_events.append({
                "timestamp": span["start_time"],
                "event": f"[Trace] {span.get('service', '')} {span.get('operation', '')} ERROR {span.get('duration_ms', 0):.0f}ms",
                "source": "trace",
                "service": span.get("service", service),
                "severity": "high",
                "event_type": "trace_error",
                "confidence": 0.9,
            })
            source_counts["traces"] += 1

    # Failure propagation
    failure_prop = state.get("failure_propagation", []) or []
    fail_evs = _extract_failure_events(failure_prop, service)
    raw_events.extend(fail_evs)

    # Causal findings
    causal_evidence = state.get("causal_evidence", []) or []
    causal_evs = _extract_causal_events(causal_evidence, service)
    raw_events.extend(causal_evs)

    # Blast radius
    blast_radius = state.get("blast_radius", {}) or {}
    raw_events.extend(_extract_blast_events(blast_radius, service))

    # Timeline from timeline_builder node (if already built)
    existing_timeline = state.get("timeline", []) or []
    raw_events.extend(_extract_existing_timeline(existing_timeline))

    # Ranked evidence with timestamps
    for ev in (state.get("ranked_evidence") or []):
        if isinstance(ev, dict) and ev.get("timestamp"):
            raw_events.append({
                "timestamp": ev["timestamp"],
                "event": f"[Evidence] {ev.get('signal', ev.get('issue', ''))[:100]}",
                "source": ev.get("source", "evidence"),
                "service": ev.get("service", service),
                "severity": ev.get("severity", "medium"),
                "event_type": "ranked_evidence",
                "confidence": 0.6,
            })

    total = len(raw_events)
    logger.info(
        f"[timeline] source_counts "
        f"metrics={source_counts['metrics']} "
        f"logs={source_counts['logs']} "
        f"k8s={source_counts['k8s']} "
        f"traces={source_counts['traces']} "
        f"deployments={source_counts['deployments']} "
        f"total={total}"
    )

    # Step 2: Normalize + filter

    events = [e for e in raw_events if e.get("timestamp")]

     # Step 3: Deduplicate
    events = _deduplicate(events)

    # Step 4: Sort chronologically

    events.sort(key=lambda e: e["timestamp"])

     # Step 5: Infer causal relationships

    events = _infer_causal_links(events)

     # Step 6: Add sequence numbers

    for i, ev in enumerate(events):
        ev["sequence"] = i + 1

   # Step 7: Detect patterns

    first_failure = _find_first_failure(events)
    cascading = _find_cascading_sequence(events)
    escalation_points = _find_escalation_points(events)

   # Step 8: Generate outputs

    markdown = _render_markdown(events, service, first_failure, cascading)
    confidence = _score_confidence(events)

    logger.info(
        f"Timeline: {len(events)} events, "
        f"first_failure={first_failure.get('service', 'none')}, "
        f"cascade_depth={len(cascading)}, "
        f"confidence={confidence['label']}"
    )

    return {
        "incident_timeline": events,
        "first_failure_event": first_failure,
        "cascading_sequence": cascading,
        "escalation_points": escalation_points,
        "timeline_markdown": markdown,
        "timeline_confidence": confidence,
    }


# Event Extraction from Sources

def _extract_metric_spike_events(structured_metrics: dict, service: str) -> list[dict]:
    """Extract timeline events from CPU/memory/restart spikes in structured metrics."""
    results = []
    if not isinstance(structured_metrics, dict):
        return results

    cpu_points = structured_metrics.get("cpu") or []
    mem_points = structured_metrics.get("memory") or []
    restart_points = structured_metrics.get("restarts") or []

    # CPU spike: value > 1000 millicores
    if cpu_points:
        values = [p.get("value", 0) for p in cpu_points if isinstance(p, dict)]
        if values:
            max_cpu = max(values)
            avg_cpu = sum(values) / len(values)
            if max_cpu > avg_cpu * 3 and max_cpu > 500:  # 3x spike above average
                peak = next((p for p in cpu_points if p.get("value") == max_cpu), {})
                results.append({
                    "timestamp": peak.get("timestamp", ""),
                    "event": f"[Metrics] CPU spike: {max_cpu:.0f}mc (avg {avg_cpu:.0f}mc, {max_cpu/avg_cpu:.1f}x)",
                    "source": "metrics",
                    "service": service,
                    "severity": "high" if max_cpu > 2000 else "medium",
                    "event_type": "cpu_spike",
                    "confidence": 0.85,
                })

    # Memory spike: > 20% increase
    if mem_points:
        values = [p.get("value", 0) for p in mem_points if isinstance(p, dict)]
        if len(values) >= 2:
            baseline = values[0]
            peak_mem = max(values)
            if baseline > 0 and peak_mem > baseline * 1.2:
                peak = next((p for p in mem_points if p.get("value") == peak_mem), {})
                results.append({
                    "timestamp": peak.get("timestamp", ""),
                    "event": f"[Metrics] Memory spike: {peak_mem:.0f}MB (baseline {baseline:.0f}MB, +{(peak_mem/baseline-1)*100:.0f}%)",
                    "source": "metrics",
                    "service": service,
                    "severity": "medium",
                    "event_type": "memory_spike",
                    "confidence": 0.8,
                })

    # Restarts: any non-zero
    if restart_points:
        for p in restart_points:
            if isinstance(p, dict) and p.get("value", 0) > 0:
                results.append({
                    "timestamp": p.get("timestamp", ""),
                    "event": f"[Metrics] Container restart detected: count={p['value']}",
                    "source": "metrics",
                    "service": service,
                    "severity": "high",
                    "event_type": "restart",
                    "confidence": 0.9,
                })
                break  # one event per restart signal is enough

    return results


def _extract_k8s_events(raw_k8s: dict, service: str) -> list[dict]:
    """Extract timeline events from K8s evidence."""
    events_data = raw_k8s.get("events", "")
    if not events_data:
        return []

    results = []

    # Handle string format (from kubectl output)
    if isinstance(events_data, str):
        for line in events_data.strip().split("\n"):
            if not line.strip() or line.startswith("LAST"):
                continue
            ev = _parse_k8s_event_line(line, service)
            if ev:
                results.append(ev)
    # Handle list format
    elif isinstance(events_data, list):
        for ev in events_data:
            reason = ev.get("reason", "")
            message = ev.get("message", "")
            timestamp = ev.get("timestamp") or ev.get("first_seen") or ev.get("last_seen", "")

            severity = _k8s_severity(reason, ev.get("type", "Normal"))

            results.append({
                "timestamp": timestamp,
                "event": f"[K8s] {reason}: {message}"[:120],
                "source": "k8s",
                "service": ev.get("service", service),
                "severity": severity,
                "event_type": "k8s_event",
                "confidence": 0.9,
            })

    return results


def _extract_gcp_events(raw_gcp: dict, service: str) -> list[dict]:
    """Extract timeline events from GCP evidence."""
    results = []

    # Error logs
    error_logs = raw_gcp.get("error_logs", "")
    if isinstance(error_logs, str) and "ERROR" in error_logs:
        for line in error_logs.split("\n"):
            if "ERROR" in line or "CRITICAL" in line:
                results.append({
                    "timestamp": _extract_timestamp_from_line(line),
                    "event": f"[GCP] {line.strip()}"[:120],
                    "source": "gcp",
                    "service": service,
                    "severity": "high",
                    "event_type": "error_log",
                    "confidence": 0.8,
                })

    # Health summary errors
    health = raw_gcp.get("health_summary", "")
    if isinstance(health, str) and "failed" in health.lower():
        results.append({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": f"[GCP] Health check degraded: {health[:80]}",
            "source": "gcp",
            "service": service,
            "severity": "medium",
            "event_type": "health_degradation",
            "confidence": 0.6,
        })

    return results


def _extract_trace_events(trace_edges: list[dict], service: str) -> list[dict]:
    """Extract timeline events from runtime trace edges."""
    results = []

    for edge in trace_edges:
        if not edge.get("has_errors") and edge.get("latency_ms", 0) < 2000:
            continue  # Only include errors or high-latency edges

        source_svc = edge.get("source", "")
        target_svc = edge.get("target", "")
        latency = edge.get("latency_ms", 0)
        has_error = edge.get("has_errors", False)

        severity = "high" if has_error else "medium"
        status = "ERROR" if has_error else f"{latency:.0f}ms"

        results.append({
            "timestamp": edge.get("timestamp", ""),
            "event": f"[Trace] {source_svc} → {target_svc} {status}"[:120],
            "source": "trace",
            "service": target_svc or service,
            "severity": severity,
            "event_type": "trace_failure" if has_error else "trace_latency",
            "confidence": 0.85,
        })

    return results


def _extract_failure_events(failures: list[dict], service: str) -> list[dict]:
    """Extract timeline events from failure propagation data."""
    results = []

    for f in failures:
        svc = f.get("service", service)
        operation = f.get("operation", "")
        status = f.get("status", "ERROR")

        results.append({
            "timestamp": f.get("timestamp", ""),
            "event": f"[Failure] {svc} {operation} — {status}"[:120],
            "source": "trace",
            "service": svc,
            "severity": "high",
            "event_type": "service_failure",
            "confidence": 0.9,
        })

    return results


def _extract_causal_events(causal_evidence: list[dict], service: str) -> list[dict]:
    """Extract high-confidence causal findings as timeline events."""
    results = []

    for ev in causal_evidence[:5]:  # Top 5 only
        score = ev.get("causal_score", 0)
        if score < 0.5:
            continue

        svc = ev.get("service") or ev.get("service_name") or service
        signal = ev.get("signal") or ev.get("issue") or ev.get("message", "")

        results.append({
            "timestamp": ev.get("timestamp", ""),
            "event": f"[Causal] {svc}: {signal}"[:120],
            "source": "causal_analysis",
            "service": svc,
            "severity": "high" if score >= 0.7 else "medium",
            "event_type": "causal_finding",
            "confidence": round(score, 2),
        })

    return results


def _extract_blast_events(blast_radius: dict, service: str) -> list[dict]:
    """Extract blast radius as a timeline event."""
    if not blast_radius or not isinstance(blast_radius, dict):
        return []

    severity = blast_radius.get("severity", "")
    if not severity or severity == "low":
        return []

    impacted = blast_radius.get("impacted_services", {})
    count = len(impacted) if isinstance(impacted, dict) else 0

    return [{
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": f"[Blast] {service} failure impacting {count} downstream services (severity: {severity})"[:120],
        "source": "blast_radius",
        "service": service,
        "severity": severity,
        "event_type": "blast_radius",
        "confidence": 0.7,
    }]


def _extract_existing_timeline(timeline: list[dict]) -> list[dict]:
    """Pass through existing timeline events (from timeline_builder node)."""
    results = []
    for ev in timeline:
        if ev.get("timestamp"):
            results.append({
                "timestamp": ev.get("timestamp", ""),
                "event": ev.get("message") or ev.get("event", ""),
                "source": ev.get("source", "timeline"),
                "service": ev.get("service", ""),
                "severity": ev.get("severity", "info"),
                "event_type": ev.get("signal_type", "precursor"),
                "confidence": ev.get("score", 0.5) if isinstance(ev.get("score"), (int, float)) else 0.5,
            })
    return results


# Deduplication

def _deduplicate(events: list[dict]) -> list[dict]:
    """Remove duplicate/near-duplicate events."""
    seen = set()
    unique = []

    for ev in events:
        # Hash on: source + service + first 50 chars of event
        key_str = f"{ev.get('source', '')}|{ev.get('service', '')}|{ev.get('event', '')[:50]}"
        key = md5(key_str.encode()).hexdigest()

        if key in seen:
            continue
        seen.add(key)
        unique.append(ev)

    if len(events) != len(unique):
        logger.info(f"Deduplicated timeline: {len(events)} → {len(unique)} events")

    return unique


# Causal Inference

def _infer_causal_links(events: list[dict]) -> list[dict]:
    """Infer causal relationships between adjacent events.

    Patterns:
    - deployment → latency/error
    - latency → timeout
    - timeout → probe failure
    - probe failure → restart
    - restart → saturation
    - error → cascading error
    """
    causal_patterns = [
        (["deploy"], ["latency", "error", "timeout", "5xx", "failure"]),
        (["latency", "slow"], ["timeout", "deadline", "probe"]),
        (["timeout", "deadline"], ["probe", "unhealthy", "backoff"]),
        (["probe", "unhealthy"], ["restart", "backoff", "crashloop"]),
        (["restart", "backoff"], ["oom", "saturation", "hpa"]),
        (["error", "failure", "5xx"], ["cascade", "propagat", "downstream"]),
    ]

    for i, ev in enumerate(events):
        if i >= len(events) - 1:
            break

        next_ev = events[i + 1]
        current_text = ev.get("event", "").lower()
        next_text = next_ev.get("event", "").lower()

        for triggers, effects in causal_patterns:
            trigger_match = any(t in current_text for t in triggers)
            effect_match = any(e in next_text for e in effects)

            if trigger_match and effect_match:
                ev["causal_link"] = next_ev.get("event", "")[:60]
                ev["causal_type"] = f"{triggers[0]}_causes_{effects[0]}"
                break

    return events


# Pattern Detection

def _find_first_failure(events: list[dict]) -> dict:
    """Find the first failure event in the timeline."""
    for ev in events:
        severity = ev.get("severity", "info")
        if severity in ("high", "critical"):
            return {
                "service": ev.get("service", "unknown"),
                "event": ev.get("event", ""),
                "timestamp": ev.get("timestamp", ""),
                "severity": severity,
                "source": ev.get("source", ""),
                "sequence": ev.get("sequence", 0),
            }
    return {}


def _find_cascading_sequence(events: list[dict]) -> list[dict]:
    """Find the cascading failure sequence — unique services in escalation order."""
    cascade = []
    seen_services: set = set()

    for ev in events:
        severity = ev.get("severity", "info")
        rank = SEVERITY_RANK.get(severity, 0)

        if rank >= 2:  # medium or above
            svc = ev.get("service", "")
            # Only add each service once — prevents same-service repeat chain
            if svc and svc not in seen_services:
                seen_services.add(svc)
                cascade.append({
                    "service": svc,
                    "event": ev.get("event", ""),
                    "timestamp": ev.get("timestamp", ""),
                    "severity": severity,
                    "sequence": ev.get("sequence", 0),
                })

    return cascade


def _find_escalation_points(events: list[dict]) -> list[dict]:
    """Find points where severity escalated."""
    points = []
    prev_rank = 0

    for ev in events:
        rank = SEVERITY_RANK.get(ev.get("severity", "info"), 0)
        if rank > prev_rank and rank >= 2:
            points.append({
                "service": ev.get("service", ""),
                "event": ev.get("event", ""),
                "timestamp": ev.get("timestamp", ""),
                "from_severity": _rank_to_severity(prev_rank),
                "to_severity": ev.get("severity", ""),
                "sequence": ev.get("sequence", 0),
            })
        prev_rank = max(prev_rank, rank)

    return points


# Output Rendering
def _render_markdown(
    events: list[dict],
    service: str,
    first_failure: dict,
    cascading: list[dict],
) -> str:
    """Render production markdown timeline."""
    if not events:
        return f"## Incident Timeline — {service}\n\nNo timeline events available.\n"

    lines = [
        f"## Incident Timeline — {service}\n",
    ]

    # First failure callout
    if first_failure:
        ff_time = _format_time(first_failure.get("timestamp", ""))
        lines.append(f"> **First Failure:** {first_failure.get('event', '')} at {ff_time}\n")

    # Table
    lines.append("| # | Time | Event | Source | Severity |")
    lines.append("|---|------|-------|--------|----------|")

    for ev in events:
        ts = _format_time(ev.get("timestamp", ""))
        event = ev.get("event", "")[:80]
        source = ev.get("source", "")
        severity = ev.get("severity", "info")
        seq = ev.get("sequence", "")

        icon = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🟢", "info": "⚪"}.get(severity, "⚪")
        lines.append(f"| {seq} | {ts} | {event} | {source} | {icon} {severity} |")

    # Causal chain
    causal_events = [e for e in events if e.get("causal_link")]
    if causal_events:
        lines.append("\n### Causal Chain\n")
        lines.append("```")
        for ev in causal_events:
            lines.append(f"{_format_time(ev['timestamp'])} {ev['event']}")
            lines.append(f"  ↓ caused: {ev['causal_link']}")
        lines.append("```")

    # Cascading sequence
    if cascading and len(cascading) >= 2:
        lines.append("\n### Cascading Failure Sequence\n")
        lines.append("```")
        for c in cascading:
            lines.append(f"{_format_time(c['timestamp'])} [{c['severity']}] {c['event']}")
        lines.append("```")

    return "\n".join(lines)


def _score_confidence(events: list[dict]) -> dict:
    """Score timeline confidence."""
    if not events:
        return {"confidence": 0.0, "label": "none", "reasons": []}

    reasons = []
    scores = []

    # Source diversity
    sources = set(e.get("source", "") for e in events)
    source_score = min(len(sources) / 4, 1.0)
    scores.append(source_score)
    if len(sources) >= 3:
        reasons.append("multi-source corroboration")

    # Event density
    scores.append(min(len(events) / 10, 1.0))
    if len(events) >= 5:
        reasons.append("sufficient event density")

    # Causal chain
    causal_count = sum(1 for e in events if e.get("causal_link"))
    scores.append(min(causal_count / 3, 1.0))
    if causal_count >= 2:
        reasons.append("causal chain detected")

    # Escalation pattern
    severities = [e.get("severity", "info") for e in events]
    values = [SEVERITY_RANK.get(s, 0) for s in severities]
    increases = sum(1 for i in range(1, len(values)) if values[i] > values[i - 1])
    if len(values) >= 3 and increases >= len(values) * 0.3:
        scores.append(0.8)
        reasons.append("severity escalation pattern")
    else:
        scores.append(0.3)

    avg = sum(scores) / len(scores) if scores else 0.0
    label = "high" if avg >= 0.7 else "medium" if avg >= 0.4 else "low"

    return {"confidence": round(avg, 3), "label": label, "reasons": reasons}


# ============================================================
# Helpers
# ============================================================


def _k8s_severity(reason: str, event_type: str) -> str:
    if reason in ("OOMKilled", "CrashLoopBackOff", "FailedScheduling"):
        return "critical"
    if reason in ("Unhealthy", "BackOff", "FailedMount", "FailedGetResourceMetric"):
        return "high"
    if event_type == "Warning":
        return "medium"
    return "info"


def _parse_k8s_event_line(line: str, service: str) -> dict | None:
    """Best-effort parse of kubectl get events output line."""
    parts = line.split()
    if len(parts) < 4:
        return None

    return {
        "timestamp": "",  # kubectl events don't always have ISO timestamps
        "event": f"[K8s] {' '.join(parts[3:])}"[:120],
        "source": "k8s",
        "service": service,
        "severity": "medium",
        "event_type": "k8s_event",
        "confidence": 0.7,
    }


def _extract_timestamp_from_line(line: str) -> str:
    """Try to extract ISO timestamp from a log line."""
    import re
    match = re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", line)
    return match.group(0) + "Z" if match else ""


def _format_time(timestamp: str) -> str:
    if not timestamp:
        return "??:??"
    try:
        ts = timestamp.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        return dt.strftime("%H:%M:%S")
    except Exception:
        return timestamp[:8] if len(timestamp) >= 8 else timestamp


def _rank_to_severity(rank: int) -> str:
    for sev, r in SEVERITY_RANK.items():
        if r == rank:
            return sev
    return "info"
