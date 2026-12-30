"""
Trace Enrichment
=================
Merges Cloud Trace span data with BigQuery logs to produce an enriched trace
structure. Stored in state["enriched_trace"] for instant follow-up queries
without re-fetching from APIs.

Service name mapping:
  BQ has container_name (e.g. "plan-build")
  Cloud Trace has service (e.g. "scheduler-staging")
  We use entity_resolution aliases + fuzzy matching to map between them.
"""

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

ENTITY_MEMORY_PATH = Path("artifacts/entity_memory/service_aliases.json")


def build_enriched_trace(
    trace_id: str,
    spans: list[dict],
    bq_logs: list[dict] | None,
    service_aliases: dict | None = None,
) -> dict:
    """
    Build enriched trace structure merging Cloud Trace spans with BQ logs.

    Args:
        trace_id: The trace ID
        spans: Parsed spans from get_trace_details()["spans"]
        bq_logs: Logs from fetch_trace_logs() or None if BQ unavailable
        service_aliases: Entity memory aliases dict (loaded from service_aliases.json)

    Returns:
        Enriched trace dict ready to store in state["enriched_trace"]
    """
    if not spans and not bq_logs:
        return {"trace_id": trace_id, "success": False, "reason": "no_spans_or_logs"}

    # Load entity memory for name mapping if not provided
    if service_aliases is None:
        service_aliases = _load_entity_memory()

    # Build service name mapping (BQ container_name <-> Cloud Trace service)
    name_map = _build_name_map(spans, bq_logs, service_aliases)

    # Compute trace timing (from spans if available, otherwise from BQ logs)
    if spans:
        trace_start, trace_end, duration_ms = _compute_trace_timing(spans)
    elif bq_logs:
        # Derive timing from BQ log timestamps
        timestamps = [l.get("timestamp", "") for l in bq_logs if l.get("timestamp")]
        if timestamps:
            trace_start = sorted(timestamps)[0]
            trace_end = sorted(timestamps)[-1]
            try:
                s = datetime.fromisoformat(trace_start.replace("Z", "+00:00"))
                e = datetime.fromisoformat(trace_end.replace("Z", "+00:00"))
                duration_ms = round((e - s).total_seconds() * 1000, 2)
            except Exception:
                duration_ms = 0.0
        else:
            trace_start, trace_end, duration_ms = "", "", 0.0
    else:
        trace_start, trace_end, duration_ms = "", "", 0.0

    # Build call chain from spans
    call_chain = _build_call_chain(spans)

    # Build services_involved from spans + BQ logs
    services_involved = _build_services_involved(spans, bq_logs, name_map)

    # Detect findings (errors, slow spans, time gaps)
    findings = _detect_findings(spans, call_chain)

    # Group BQ logs by service
    bq_logs_by_service = _group_bq_logs_by_service(bq_logs, name_map) if bq_logs else {}

    return {
        "trace_id": trace_id,
        "success": True,
        "trace_start": trace_start,
        "trace_end": trace_end,
        "duration_ms": duration_ms,
        "services_involved": services_involved,
        "call_chain": call_chain,
        "findings": findings,
        "bq_logs_by_service": bq_logs_by_service,
        "name_map": name_map,
        "total_spans": len(spans),
        "total_bq_logs": len(bq_logs) if bq_logs else 0,
    }


def _load_entity_memory() -> dict:
    """Load service aliases from entity memory."""
    try:
        if ENTITY_MEMORY_PATH.exists():
            return json.loads(ENTITY_MEMORY_PATH.read_text())
    except Exception as e:
        logger.debug(f"[trace_enrichment] entity memory load failed: {e}")
    return {}


def _build_name_map(
    spans: list[dict],
    bq_logs: list[dict] | None,
    entity_memory: dict,
) -> dict:
    """
    Build bidirectional mapping between BQ container_name and Cloud Trace service.

    Returns:
        {
            "trace_to_container": {"scheduler-staging": "plan-build"},
            "container_to_trace": {"plan-build": "scheduler-staging"},
        }
    """
    trace_to_container: dict[str, str] = {}
    container_to_trace: dict[str, str] = {}

    # Get unique trace service names
    trace_services = set()
    for span in spans:
        svc = span.get("service", "")
        if svc and svc != "unknown":
            trace_services.add(svc)

    # Get unique BQ container names
    bq_containers = set()
    if bq_logs:
        for log in bq_logs:
            cn = log.get("container_name", "")
            if cn:
                bq_containers.add(cn)

    # Strategy 1: Use entity memory aliases (most reliable)
    for _key, entry in entity_memory.items():
        canonical = entry.get("canonical_service_name", "")
        k8s_name = entry.get("resolved_k8s_name", "")
        gcp_names = entry.get("resolved_gcp_names", [])

        # Match GCP names to trace services
        for gcp_name in gcp_names:
            for trace_svc in trace_services:
                if _names_match(gcp_name, trace_svc):
                    # Map to the canonical/k8s name which BQ likely uses
                    if k8s_name and k8s_name in bq_containers:
                        trace_to_container[trace_svc] = k8s_name
                        container_to_trace[k8s_name] = trace_svc
                    elif canonical and canonical in bq_containers:
                        trace_to_container[trace_svc] = canonical
                        container_to_trace[canonical] = trace_svc

    # Strategy 2: Normalized fuzzy matching for unmapped services
    for trace_svc in trace_services:
        if trace_svc in trace_to_container:
            continue
        normalized_trace = _normalize_service_name(trace_svc)
        for container in bq_containers:
            if container in container_to_trace:
                continue
            normalized_container = _normalize_service_name(container)
            if normalized_trace == normalized_container:
                trace_to_container[trace_svc] = container
                container_to_trace[container] = trace_svc
                break

    # Strategy 3: Substring matching for remaining
    for trace_svc in trace_services:
        if trace_svc in trace_to_container:
            continue
        for container in bq_containers:
            if container in container_to_trace:
                continue
            if _substring_match(trace_svc, container):
                trace_to_container[trace_svc] = container
                container_to_trace[container] = trace_svc
                break

    return {
        "trace_to_container": trace_to_container,
        "container_to_trace": container_to_trace,
    }


def _names_match(name_a: str, name_b: str) -> bool:
    """Check if two service names refer to the same service (case-insensitive, ignoring separators)."""
    return _normalize_service_name(name_a) == _normalize_service_name(name_b)


def _normalize_service_name(name: str) -> str:
    """Normalize service name by removing separators, namespace suffixes, and lowercasing."""
    n = name.lower()
    # Remove common suffixes: -staging, -production, -api, -compute, etc.
    for suffix in ("-staging", "-production", "-prod", "-staging", "-dev"):
        if n.endswith(suffix):
            n = n[: -len(suffix)]
    # Remove all separators for comparison
    return n.replace("-", "").replace("_", "").replace(".", "")


def _substring_match(trace_svc: str, container: str) -> bool:
    """Check if one name is contained within the other (normalized)."""
    a = _normalize_service_name(trace_svc)
    b = _normalize_service_name(container)
    return a in b or b in a


def _compute_trace_timing(spans: list[dict]) -> tuple[str, str, float]:
    """Compute trace start, end, and total duration in ms."""
    starts = []
    ends = []
    for span in spans:
        if span.get("start_time"):
            starts.append(span["start_time"])
        if span.get("end_time"):
            ends.append(span["end_time"])

    if not starts or not ends:
        return "", "", 0.0

    trace_start = sorted(starts)[0]
    trace_end = sorted(ends)[-1]

    try:
        s = datetime.fromisoformat(trace_start.replace("Z", "+00:00"))
        e = datetime.fromisoformat(trace_end.replace("Z", "+00:00"))
        duration_ms = round((e - s).total_seconds() * 1000, 2)
    except Exception:
        duration_ms = 0.0

    return trace_start, trace_end, duration_ms


def _build_call_chain(spans: list[dict]) -> list[dict]:
    """Build sequential call chain from spans."""
    chain = []
    for span in spans:
        try:
            start = span.get("start_time", "")
            end = span.get("end_time", "")
            duration_ms = 0.0
            if start and end:
                s = datetime.fromisoformat(start.replace("Z", "+00:00"))
                e = datetime.fromisoformat(end.replace("Z", "+00:00"))
                duration_ms = round((e - s).total_seconds() * 1000, 2)
        except Exception:
            duration_ms = 0.0

        chain.append({
            "service": span.get("service", "unknown"),
            "action": span.get("name", ""),
            "time": span.get("start_time", ""),
            "duration_ms": duration_ms,
            "status": span.get("status", "OK"),
            "span_id": span.get("span_id", ""),
            "parent_span_id": span.get("parent_span_id", ""),
        })

    return chain


def _build_services_involved(
    spans: list[dict],
    bq_logs: list[dict] | None,
    name_map: dict,
) -> list[dict]:
    """Build per-service summary combining span data and BQ log counts."""
    # Aggregate span data per trace service
    span_data: dict[str, dict] = {}
    for span in spans:
        svc = span.get("service", "unknown")
        if svc not in span_data:
            span_data[svc] = {
                "trace_service": svc,
                "container_name": name_map.get("trace_to_container", {}).get(svc, ""),
                "first_timestamp": span.get("start_time", ""),
                "last_timestamp": span.get("end_time", ""),
                "span_count": 0,
                "has_errors": False,
                "error_messages": [],
            }
        entry = span_data[svc]
        entry["span_count"] += 1
        if span.get("status", "").upper() == "ERROR":
            entry["has_errors"] = True
            error_msg = span.get("grpc_error", "") or ""
            if error_msg and error_msg not in entry["error_messages"]:
                entry["error_messages"].append(error_msg)
        # Update timestamps
        if span.get("start_time") and (not entry["first_timestamp"] or span["start_time"] < entry["first_timestamp"]):
            entry["first_timestamp"] = span["start_time"]
        if span.get("end_time") and (not entry["last_timestamp"] or span["end_time"] > entry["last_timestamp"]):
            entry["last_timestamp"] = span["end_time"]

    # Aggregate BQ log counts per container
    bq_counts: dict[str, dict] = {}
    if bq_logs:
        for log in bq_logs:
            cn = log.get("container_name", "")
            if not cn:
                continue
            if cn not in bq_counts:
                bq_counts[cn] = {"log_count": 0, "error_count": 0, "error_messages": []}
            bq_counts[cn]["log_count"] += 1
            if log.get("severity", "").upper() in ("ERROR", "CRITICAL"):
                bq_counts[cn]["error_count"] += 1
                msg = (log.get("message", "") or "")[:200]
                if msg and len(bq_counts[cn]["error_messages"]) < 5:
                    bq_counts[cn]["error_messages"].append(msg)

    # Merge span data with BQ counts
    services = []
    for svc, data in span_data.items():
        container = data["container_name"]
        bq_info = bq_counts.get(container, {}) if container else {}
        services.append({
            "trace_service": data["trace_service"],
            "container_name": container,
            "first_timestamp": data["first_timestamp"],
            "last_timestamp": data["last_timestamp"],
            "span_count": data["span_count"],
            "log_count": bq_info.get("log_count", 0),
            "has_errors": data["has_errors"] or bq_info.get("error_count", 0) > 0,
            "error_messages": data["error_messages"] + bq_info.get("error_messages", []),
        })

    # Add BQ-only services (services with logs but no spans)
    trace_containers = {name_map.get("trace_to_container", {}).get(s, "") for s in span_data}
    for cn, info in bq_counts.items():
        if cn not in trace_containers:
            trace_svc = name_map.get("container_to_trace", {}).get(cn, "")
            services.append({
                "trace_service": trace_svc,
                "container_name": cn,
                "first_timestamp": "",
                "last_timestamp": "",
                "span_count": 0,
                "log_count": info["log_count"],
                "has_errors": info["error_count"] > 0,
                "error_messages": info.get("error_messages", []),
            })

    return services


def _detect_findings(spans: list[dict], call_chain: list[dict]) -> dict:
    """Detect errors, slow spans, and time gaps in the trace."""
    errors = []
    slow_spans = []
    time_gaps = []

    # Errors
    for item in call_chain:
        if item.get("status", "").upper() == "ERROR":
            errors.append({
                "service": item["service"],
                "action": item["action"],
                "time": item["time"],
            })

    # Slow spans (> 1 second)
    for item in call_chain:
        if item.get("duration_ms", 0) > 1000:
            slow_spans.append({
                "service": item["service"],
                "action": item["action"],
                "duration_ms": item["duration_ms"],
            })

    # Time gaps between consecutive spans (> 500ms gap)
    sorted_chain = sorted(call_chain, key=lambda x: x.get("time", ""))
    for i in range(1, len(sorted_chain)):
        prev = sorted_chain[i - 1]
        curr = sorted_chain[i]
        try:
            prev_end_span = None
            for span in spans:
                if span.get("span_id") == prev.get("span_id"):
                    prev_end_span = span
                    break
            if prev_end_span and prev_end_span.get("end_time") and curr.get("time"):
                end_t = datetime.fromisoformat(prev_end_span["end_time"].replace("Z", "+00:00"))
                start_t = datetime.fromisoformat(curr["time"].replace("Z", "+00:00"))
                gap_ms = (start_t - end_t).total_seconds() * 1000
                if gap_ms > 500:
                    time_gaps.append({
                        "from_service": prev["service"],
                        "to_service": curr["service"],
                        "gap_ms": round(gap_ms, 2),
                    })
        except Exception:
            continue

    return {
        "errors": errors,
        "slow_spans": slow_spans,
        "time_gaps": time_gaps,
        "error_count": len(errors),
        "slow_span_count": len(slow_spans),
    }


def _group_bq_logs_by_service(
    bq_logs: list[dict],
    name_map: dict,
) -> dict:
    """Group BQ logs by container_name for follow-up deep dives."""
    grouped: dict[str, list[dict]] = {}
    for log in bq_logs:
        cn = log.get("container_name", "") or "unknown"
        if cn not in grouped:
            grouped[cn] = []
        # Keep log entries compact for state storage
        grouped[cn].append({
            "timestamp": log.get("timestamp", ""),
            "severity": log.get("severity", ""),
            "message": log.get("message", "")[:500],
            "span_id": log.get("span_id", ""),
        })
    return grouped


def lookup_enriched_trace(enriched_trace: dict, query: str, service_filter: str = "") -> dict | None:
    """
    Check if a follow-up query can be answered from enriched_trace state.

    Args:
        enriched_trace: The stored enriched_trace dict from state
        query: The user's follow-up question
        service_filter: Optional service name to filter by

    Returns:
        Dict with relevant data if found, None if cannot answer from state
    """
    if not enriched_trace or not enriched_trace.get("success"):
        return None

    query_lower = query.lower()

    # Resolve service filter to container_name using name_map
    resolved_service = ""
    if service_filter:
        name_map = enriched_trace.get("name_map", {})
        sf_lower = service_filter.lower().strip()
        # Check if it's already a container name
        bq_services = enriched_trace.get("bq_logs_by_service", {})
        if sf_lower in {k.lower() for k in bq_services}:
            resolved_service = next(k for k in bq_services if k.lower() == sf_lower)
        else:
            # Try trace_to_container mapping
            t2c = name_map.get("trace_to_container", {})
            for trace_svc, container in t2c.items():
                if sf_lower in trace_svc.lower() or sf_lower in container.lower():
                    resolved_service = container
                    break
            # Try normalized match against services_involved
            if not resolved_service:
                for svc_info in enriched_trace.get("services_involved", []):
                    if (sf_lower in (svc_info.get("container_name", "") or "").lower() or
                            sf_lower in (svc_info.get("trace_service", "") or "").lower()):
                        resolved_service = svc_info.get("container_name", "") or svc_info.get("trace_service", "")
                        break

    result = {"trace_id": enriched_trace["trace_id"], "source": "enriched_trace_cache"}

    # Error queries
    error_keywords = ("error", "fail", "issue", "problem", "kya error", "kya hua", "what went wrong", "crash")
    if any(kw in query_lower for kw in error_keywords):
        if resolved_service:
            # Find errors for this specific service
            svc_info = None
            for s in enriched_trace.get("services_involved", []):
                if resolved_service.lower() in (s.get("container_name", "").lower(), s.get("trace_service", "").lower()):
                    svc_info = s
                    break
            if svc_info:
                result["service"] = resolved_service
                result["has_errors"] = svc_info.get("has_errors", False)
                result["error_messages"] = svc_info.get("error_messages", [])
                # Include error logs from BQ
                logs = enriched_trace.get("bq_logs_by_service", {}).get(resolved_service, [])
                result["error_logs"] = [l for l in logs if l.get("severity", "").upper() in ("ERROR", "CRITICAL")][:20]
                return result
        else:
            # Return all errors across trace
            result["findings"] = enriched_trace.get("findings", {})
            result["services_with_errors"] = [
                s for s in enriched_trace.get("services_involved", [])
                if s.get("has_errors")
            ]
            return result

    # Logs / detail queries
    log_keywords = ("log", "logs", "detail", "show me", "dikhao", "batao")
    if any(kw in query_lower for kw in log_keywords):
        if resolved_service:
            logs = enriched_trace.get("bq_logs_by_service", {}).get(resolved_service, [])
            if logs:
                result["service"] = resolved_service
                result["logs"] = logs[:50]  # Cap for context window
                result["log_count"] = len(logs)
                return result
        else:
            # Summary of all logs
            bq_by_svc = enriched_trace.get("bq_logs_by_service", {})
            result["log_summary"] = {k: len(v) for k, v in bq_by_svc.items()}
            return result

    # Timeline / call chain queries
    timeline_keywords = ("timeline", "sequence", "chain", "flow", "order", "call")
    if any(kw in query_lower for kw in timeline_keywords):
        result["call_chain"] = enriched_trace.get("call_chain", [])
        result["duration_ms"] = enriched_trace.get("duration_ms", 0)
        return result

    # Service list queries
    service_keywords = ("service", "involved", "affected", "which", "kitne", "kaun")
    if any(kw in query_lower for kw in service_keywords):
        result["services_involved"] = enriched_trace.get("services_involved", [])
        return result

    # Duration / performance queries
    perf_keywords = ("slow", "latency", "duration", "time", "performance", "speed")
    if any(kw in query_lower for kw in perf_keywords):
        result["duration_ms"] = enriched_trace.get("duration_ms", 0)
        result["slow_spans"] = enriched_trace.get("findings", {}).get("slow_spans", [])
        result["time_gaps"] = enriched_trace.get("findings", {}).get("time_gaps", [])
        return result

    # Generic: return full summary if query mentions the trace or is ambiguous
    if enriched_trace.get("trace_id", "")[:8] in query_lower:
        result["summary"] = {
            "duration_ms": enriched_trace.get("duration_ms", 0),
            "total_spans": enriched_trace.get("total_spans", 0),
            "total_bq_logs": enriched_trace.get("total_bq_logs", 0),
            "services_involved": enriched_trace.get("services_involved", []),
            "findings": enriched_trace.get("findings", {}),
        }
        return result

    return None
