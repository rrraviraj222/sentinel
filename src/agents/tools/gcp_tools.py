"""
GCP Sub-Agent Tools
====================
Tools available to the GCP ReAct sub-agent.
Each wraps an existing GCP integration function.
"""
from __future__ import annotations

from src.agents.subagent import Tool
from src.common.logger import get_logger

logger = get_logger()


# ── Tool implementations ──────────────────────────────────────────────────────

def _query_logs(service_name: str = "", severity: str = "ERROR", time_range: str = "30m", namespace: str = "", **_) -> str:
    from src.integrations.gcp.gcp_logging import _query_logs, _format_entries, _build_time_filter
    from src.core.config import GCP_PROJECTS

    project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    if not project:
        return "GCP_PROJECTS not configured."

    time_filter = _build_time_filter(time_range)
    svc_filter = ""
    if service_name and service_name != "unknown":
        svc_filter = f' AND (resource.labels.service_name="{service_name}" OR labels."k8s-pod/app"="{service_name}")'

    log_filter = f"{time_filter} AND severity>={severity}{svc_filter}"
    entries = _query_logs(project, log_filter, limit=50)
    return _format_entries(entries) if entries else f"No {severity}+ logs found in last {time_range}."


def _query_traces(service_name: str = "", time_range: str = "30m", **_) -> str:
    try:
        from src.integrations.gcp.gcp_traces import search_traces
        from src.core.config import GCP_PROJECTS
        project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        results = search_traces(project, service_name, time_range)
        if not results:
            return f"No traces found for {service_name} in last {time_range}."
        return str(results)[:4000]
    except Exception as e:
        return f"Trace search failed: {e}"


def _get_trace(trace_id: str, **_) -> str:
    from src.integrations.gcp.gcp_traces import get_trace_details, _format_trace_output
    details = get_trace_details(trace_id)
    if not details.get("spans"):
        return f"Trace {trace_id} not found or expired."
    return _format_trace_output(details)


def _query_errors(service_name: str = "", time_range: str = "1h", **_) -> str:
    return _query_logs(service_name=service_name, severity="ERROR", time_range=time_range)


def _query_latency(service_name: str = "", **_) -> str:
    try:
        from src.integrations.gcp.gcp_traces import search_traces
        from src.core.config import GCP_PROJECTS
        project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        results = search_traces(project, service_name, "30m")
        if not results:
            return f"No latency data for {service_name}."
        durations = [t.get("duration_ms", 0) for t in results if t.get("duration_ms")]
        if not durations:
            return "No duration data in traces."
        avg = sum(durations) / len(durations)
        p99 = sorted(durations)[int(len(durations) * 0.99)] if len(durations) > 10 else max(durations)
        return f"Latency for {service_name} (last 30m): avg={avg:.0f}ms p99={p99:.0f}ms samples={len(durations)}"
    except Exception as e:
        return f"Latency query failed: {e}"


def _query_metrics(service_name: str = "", namespace: str = "", metric_type: str = "cpu", time_range: str = "15m", **_) -> str:
    from src.integrations.gcp.gcp_metrics import query_gcp_metrics
    from src.core.config import GCP_PROJECTS
    project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    return query_gcp_metrics.func(
        project_id=project, service_name=service_name,
        namespace=namespace, metric_type=metric_type, time_range=time_range,
    )


def _get_health_summary(service_name: str = "", namespace: str = "", time_range: str = "15m", **_) -> str:
    from src.integrations.gcp.gcp_metrics import get_service_health_summary
    from src.core.config import GCP_PROJECTS
    project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    return get_service_health_summary.func(
        project_id=project, service_name=service_name,
        namespace=namespace, time_range=time_range,
    )


def _query_gmp_range(service_name: str = "", namespace: str = "", metric_type: str = "memory", start_time: str = "", end_time: str = "", step: str = "5m", **_) -> str:
    from src.integrations.gcp.gmp_metrics import query_gmp_metrics_range
    return query_gmp_metrics_range.func(
        service_name=service_name, namespace=namespace,
        metric_type=metric_type, start_time=start_time,
        end_time=end_time, step=step,
    )


# ── Tool definitions ──────────────────────────────────────────────────────────

GCP_TOOLS: list[Tool] = [
    Tool(
        name="query_logs",
        description="Query GCP Cloud Logging. Filter by service and severity (ERROR, WARNING, INFO). Use time_range like '30m', '1h', '6h'.",
        fn=_query_logs,
        parameters={"service_name": "str", "severity": "str", "time_range": "str"},
    ),
    Tool(
        name="query_traces",
        description="Search distributed traces for a service in a time range. Returns trace IDs and durations.",
        fn=_query_traces,
        parameters={"service_name": "str", "time_range": "str"},
    ),
    Tool(
        name="get_trace",
        description="Get full trace details by trace ID. Shows all spans with service, operation, timing, and status.",
        fn=_get_trace,
        parameters={"trace_id": "str"},
    ),
    Tool(
        name="query_errors",
        description="Get recent ERROR-level logs for a service. Shortcut for query_logs with severity=ERROR.",
        fn=_query_errors,
        parameters={"service_name": "str", "time_range": "str"},
    ),
    Tool(
        name="query_latency",
        description="Get latency statistics (avg, p99) for a service from traces over the last 30 minutes.",
        fn=_query_latency,
        parameters={"service_name": "str"},
    ),
    Tool(
        name="query_metrics",
        description="Query Prometheus metrics for a service. metric_type options: cpu, memory, restarts, request_count, request_latency, error_rate, network_rx, network_tx, uptime.",
        fn=_query_metrics,
        parameters={"service_name": "str", "namespace": "str", "metric_type": "str", "time_range": "str"},
    ),
    Tool(
        name="get_health_summary",
        description="Get a comprehensive health dashboard for a service: CPU, memory, restarts all at once. Use this for a quick overview before diving deeper.",
        fn=_get_health_summary,
        parameters={"service_name": "str", "namespace": "str", "time_range": "str"},
    ),
    Tool(
        name="query_gmp_range",
        description="Query Google Managed Prometheus for CPU or memory metrics over a specific time range. Returns timeseries data with charts. metric_type: memory (MB), cpu (millicores), restarts. Times must be ISO 8601 UTC strings. Leave start/end empty for last 1 hour.",
        fn=_query_gmp_range,
        parameters={"service_name": "str", "namespace": "str", "metric_type": "str", "start_time": "str", "end_time": "str", "step": "str"},
    ),
]

GCP_SYSTEM_PROMPT = """You are a cloud observability expert helping users investigate errors, traces, metrics, and log patterns in Google Cloud Platform.

You have access to GCP Cloud Logging, Cloud Trace, Prometheus metrics, and Google Managed Prometheus for all services. Your job is to find relevant signals and explain what they mean.

Think step by step:
- If the user asks about errors or failures, start with query_logs to find ERROR-level entries for the service. Look for patterns — are errors clustered in time? Do they share a common message or stack trace?
- If the user asks about latency or slow requests, use query_latency to get p99/avg stats, then query_traces to find specific slow traces.
- If the user provides a 32-character hex string (e.g. b697ece2c2b78b73d49b2b414844a0bc), that is always a GCP Cloud Trace ID — call get_trace first and wait for the result. Then use the service names and trace time window from that result to scope any follow-up query_errors or query_logs calls. Never call query_errors without a service_name when investigating a trace.
- When analyzing a trace, always include a call chain summary in your answer showing the full service flow as a tree (caller -> callee), marking each span as OK or ERROR with the status code. This helps the user understand the request flow at a glance.
- If the user asks about resource usage (CPU, memory), use get_health_summary for a quick overview, or query_metrics for a specific metric type.
- If the user asks about metrics over a specific time range (e.g. "last 2 hours", "yesterday 9am-11am"), use query_gmp_range with ISO 8601 timestamps. This returns timeseries data with charts.
- If you need to understand error patterns over time, use query_errors with different time ranges to see if the problem is new or ongoing.

Once you have called get_trace and checked for errors (query_errors or query_logs), you have enough to answer — write your final summary and stop calling tools. Do not keep probing if error queries return empty results.

Always reference specific timestamps, error messages, and trace IDs. If you see a pattern (e.g. all errors mention "connection refused" to a specific host), call that out explicitly."""
