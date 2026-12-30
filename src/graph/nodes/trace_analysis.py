"""
Trace Analysis Node
====================
Fetches GCP Cloud Trace spans, extracts service-to-service edges,
builds runtime dependency graph, detects latency hotspots and failure propagation.

Uses existing integrations:
- src.integrations.gcp.gcp_traces.get_trace_details
- src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph.resolve_trace_spans
- src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph.extract_edges_from_cloud_trace_spans
- src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph.extract_dependency_edges_from_trace
"""

from collections import defaultdict
from datetime import datetime

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.graph.intelligence.runtime_dependency_graph import analyze_runtime_dependencies
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("trace_analysis", fallback={})
def trace_analysis_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {}) or {}
    trace_ids = parsed.get("trace_ids", []) or parsed.get("trace_id", []) or []
    service = parsed.get("service_name", "unknown")
    time_range = parsed.get("time_range", "30m")

    if isinstance(trace_ids, str):
        trace_ids = [trace_ids] if trace_ids else []

    # ──────────────────────────────────────────────────────────
    # Step 1: Resolve trace spans from GCP Cloud Trace
    # ──────────────────────────────────────────────────────────

    all_spans = []
    all_edges = []

    if trace_ids:
        all_spans, all_edges = _fetch_spans_from_trace_ids(trace_ids)

    # If no trace_ids provided, try to find recent traces for the service
    if not all_spans and service and service != "unknown":
        trace_ids_found = _find_recent_trace_ids(service, time_range)
        if trace_ids_found:
            all_spans, all_edges = _fetch_spans_from_trace_ids(trace_ids_found)

    if not all_spans and not all_edges:
        logger.info("No trace data available, skipping trace analysis")
        return {}

    # ──────────────────────────────────────────────────────────
    # Step 2: Build runtime_trace_edges from extracted edges
    # ──────────────────────────────────────────────────────────

    runtime_trace_edges = _build_runtime_edges(all_edges, all_spans)

    # ──────────────────────────────────────────────────────────
    # Step 3: Runtime dependency intelligence
    # ──────────────────────────────────────────────────────────

    dep_intelligence = analyze_runtime_dependencies(
        runtime_trace_edges=runtime_trace_edges,
        existing_dependency_map=state.get("dependency_lookup") or None,
    )

    runtime_dep_graph = dep_intelligence["runtime_dependency_graph"]

    # ──────────────────────────────────────────────────────────
    # Step 4: Detect critical path (slowest chain)
    # ──────────────────────────────────────────────────────────

    critical_path = _find_critical_path(all_spans)

    # ──────────────────────────────────────────────────────────
    # Step 5: Detect latency hotspots
    # ──────────────────────────────────────────────────────────

    latency_hotspots = _detect_latency_hotspots(all_spans)

    # ──────────────────────────────────────────────────────────
    # Step 6: Detect failure propagation
    # ──────────────────────────────────────────────────────────

    failure_propagation = _detect_failure_propagation(all_spans)

    # ──────────────────────────────────────────────────────────
    # Log summary
    # ──────────────────────────────────────────────────────────

    logger.info(
        f"Trace analysis: {len(all_spans)} spans, "
        f"{len(runtime_trace_edges)} edges, "
        f"{len(latency_hotspots)} hotspots, "
        f"{len(failure_propagation)} failures"
    )

    return {
        "trace_findings": runtime_trace_edges,
        "runtime_trace_edges": runtime_trace_edges,
        "runtime_dependency_graph": runtime_dep_graph,
        "critical_path": critical_path,
        "latency_hotspots": latency_hotspots,
        "failure_propagation": failure_propagation,
        "dependency_risk_scores": dep_intelligence["dependency_risk_scores"],
        "bottleneck_services": dep_intelligence["bottleneck_services"],
        "cascading_failure_paths": dep_intelligence["cascading_failure_paths"],
        "critical_services": dep_intelligence["critical_services"],
        "blast_amplifiers": dep_intelligence["blast_amplifiers"],
    }


# ============================================================
# Internal: Fetch spans using existing GCP integrations
# ============================================================


def _fetch_spans_from_trace_ids(trace_ids: list[str]) -> tuple[list[dict], list[dict]]:
    """Fetch spans and extract edges for given trace IDs using existing code."""
    from src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph import (
        resolve_trace_spans,
        extract_edges_from_cloud_trace_spans,
    )

    all_spans = []
    all_edges = []

    for trace_id in trace_ids[:5]:  # Limit to avoid overload
        try:
            spans = resolve_trace_spans(trace_id)
            if spans:
                all_spans.extend(spans)
                edges = extract_edges_from_cloud_trace_spans(trace_id, spans)
                all_edges.extend(edges)
                logger.info(f"Trace {trace_id[:12]}: {len(spans)} spans, {len(edges)} edges")
        except Exception as e:
            logger.warning(f"Failed to resolve trace {trace_id[:12]}: {e}")

    return all_spans, all_edges


def _find_recent_trace_ids(service: str, time_range: str) -> list[str]:
    """Find recent trace IDs for a service using existing GCP trace search."""
    try:
        from src.integrations.gcp.gcp_traces import list_recent_trace_ids

        minutes = _parse_time_range(time_range)
        trace_ids = list_recent_trace_ids(service, minutes_back=minutes, limit=3)
        if trace_ids:
            logger.info(f"Found {len(trace_ids)} recent traces for {service}")
        return trace_ids
    except Exception as e:
        logger.warning(f"Failed to find recent traces for {service}: {e}")
        return []


# ============================================================
# Internal: Build runtime edges from extracted dependency edges
# ============================================================


def _build_runtime_edges(edges: list[dict], spans: list[dict]) -> list[dict]:
    """Convert extracted edges into runtime_trace_edges format with latency/error info."""
    # Build latency map from spans
    span_latency = {}
    for span in spans:
        svc = span.get("service", "unknown")
        start = span.get("start_time", "")
        end = span.get("end_time", "")
        latency_ms = _calculate_latency_ms(start, end)
        if latency_ms > 0:
            if svc not in span_latency:
                span_latency[svc] = []
            span_latency[svc].append(latency_ms)

    # Build error set from spans
    error_services = set()
    for span in spans:
        if span.get("status", "").upper() == "ERROR":
            error_services.add(span.get("service", ""))

    # Deduplicate and enrich edges
    seen = set()
    runtime_edges = []

    for edge in edges:
        source = edge.get("source_service", "")
        target = edge.get("target_service", "")

        if not source or not target:
            continue

        key = (source, target)
        if key in seen:
            continue
        seen.add(key)

        # Get latency for target service
        target_latencies = span_latency.get(target, [])
        avg_latency = sum(target_latencies) / len(target_latencies) if target_latencies else 0

        has_errors = target in error_services or source in error_services

        runtime_edges.append({
            "source": source,
            "target": target,
            "endpoint": edge.get("endpoint", ""),
            "protocol": edge.get("protocol", "unknown"),
            "trace_id": edge.get("trace_id", ""),
            "latency_ms": round(avg_latency, 2),
            "has_errors": has_errors,
            "confidence": 0.9,  # High confidence — from real trace
        })

    return runtime_edges



# ============================================================
# Internal: Critical path, hotspots, failure propagation
# ============================================================


def _find_critical_path(spans: list[dict]) -> list[dict]:
    """Find the critical path — ordered by start_time, showing the request flow."""
    if not spans:
        return []

    # Build parent-child map
    span_map = {}
    for span in spans:
        sid = span.get("span_id", "")
        if sid:
            span_map[sid] = span

    # Find root span (no parent)
    roots = [s for s in spans if not s.get("parent_span_id")]
    if not roots:
        return []

    # Walk from root following slowest child
    root = max(roots, key=lambda s: _calculate_latency_ms(s.get("start_time", ""), s.get("end_time", "")))

    children_map = defaultdict(list)
    for span in spans:
        pid = span.get("parent_span_id", "")
        if pid:
            children_map[pid].append(span)

    path = []
    current = root

    while current:
        latency = _calculate_latency_ms(current.get("start_time", ""), current.get("end_time", ""))
        path.append({
            "service": current.get("service", "unknown"),
            "operation": current.get("name", ""),
            "latency_ms": round(latency, 2),
            "status": current.get("status", "OK"),
            "timestamp": current.get("start_time", ""),
            "is_error": current.get("status", "").upper() == "ERROR",
        })

        children = children_map.get(current.get("span_id", ""), [])
        if not children:
            break

        # Follow slowest child
        current = max(children, key=lambda c: _calculate_latency_ms(c.get("start_time", ""), c.get("end_time", "")))

    return path


def _detect_latency_hotspots(spans: list[dict]) -> list[dict]:
    """Detect services with abnormally high latency."""
    service_latencies = defaultdict(list)

    for span in spans:
        svc = span.get("service", "unknown")
        latency = _calculate_latency_ms(span.get("start_time", ""), span.get("end_time", ""))
        if latency > 0 and svc != "unknown":
            service_latencies[svc].append(latency)

    if not service_latencies:
        return []

    all_lats = [l for lats in service_latencies.values() for l in lats]
    global_avg = sum(all_lats) / len(all_lats) if all_lats else 0
    threshold = max(global_avg * 2, 500)

    hotspots = []
    for svc, latencies in service_latencies.items():
        avg = sum(latencies) / len(latencies)
        sorted_lats = sorted(latencies)
        p99_idx = min(int(len(sorted_lats) * 0.99), len(sorted_lats) - 1)
        p99 = sorted_lats[p99_idx]

        hotspots.append({
            "service": svc,
            "avg_latency_ms": round(avg, 2),
            "p99_latency_ms": round(p99, 2),
            "call_count": len(latencies),
            "is_bottleneck": avg > threshold,
            "latency_ratio": round(avg / max(global_avg, 1), 2),
        })

    hotspots.sort(key=lambda h: h["latency_ratio"], reverse=True)
    return hotspots


def _detect_failure_propagation(spans: list[dict]) -> list[dict]:
    """Detect failure propagation — ordered by timestamp (earliest first)."""
    error_spans = [s for s in spans if s.get("status", "").upper() == "ERROR"]

    if not error_spans:
        return []

    error_spans.sort(key=lambda s: s.get("start_time", ""))

    seen = set()
    failures = []

    for span in error_spans:
        svc = span.get("service", "unknown")
        if svc in seen:
            continue
        seen.add(svc)

        failures.append({
            "service": svc,
            "operation": span.get("name", ""),
            "status": span.get("status", "ERROR"),
            "http_status": span.get("http_status", ""),
            "grpc_status": span.get("grpc_status", ""),
            "grpc_error": span.get("grpc_error", ""),
            "latency_ms": _calculate_latency_ms(span.get("start_time", ""), span.get("end_time", "")),
            "timestamp": span.get("start_time", ""),
        })

    return failures


# ============================================================
# Helpers
# ============================================================


def _calculate_latency_ms(start: str, end: str) -> float:
    """Calculate latency in ms from ISO timestamps."""
    if not start or not end:
        return 0.0
    try:
        s = datetime.fromisoformat(start.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end.replace("Z", "+00:00"))
        return max((e - s).total_seconds() * 1000, 0)
    except Exception:
        return 0.0


def _parse_time_range(time_range: str) -> int:
    """Parse time range string to minutes."""
    try:
        time_range = time_range.strip().lower()
        if time_range.endswith("m"):
            return int(time_range[:-1])
        elif time_range.endswith("h"):
            return int(time_range[:-1]) * 60
        elif time_range.endswith("d"):
            return int(time_range[:-1]) * 1440
        return 30
    except (ValueError, IndexError):
        return 30
