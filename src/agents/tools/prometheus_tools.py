"""
Prometheus Sub-Agent Tools
===========================
Tools available to the Prometheus/metrics ReAct sub-agent.
"""
from __future__ import annotations

from src.agents.subagent import Tool
from src.common.logger import get_logger

logger = get_logger()


def _query_cpu(service_name: str, namespace: str = "", **_) -> str:
    return _query_metric(service_name, namespace, "cpu")


def _query_memory(service_name: str, namespace: str = "", **_) -> str:
    return _query_metric(service_name, namespace, "memory")


def _query_latency_metric(service_name: str, namespace: str = "", **_) -> str:
    return _query_metric(service_name, namespace, "latency")


def _query_error_rate(service_name: str, namespace: str = "", **_) -> str:
    return _query_metric(service_name, namespace, "error_rate")


def _query_restarts(service_name: str, namespace: str = "", **_) -> str:
    return _query_metric(service_name, namespace, "restarts")


def _query_metric(service_name: str, namespace: str, metric_type: str) -> str:
    try:
        from src.integrations.metrics_provider import MetricsProvider
        from src.core.config import GCP_PROJECTS

        project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        mp = MetricsProvider(service=service_name, namespace=namespace, project_id=project)
        structured = mp.get_structured_metrics()

        data = structured.get(metric_type) or []
        if not data:
            return f"No {metric_type} data available for {service_name}."

        # Format time series
        lines = [f"{metric_type} for {service_name} ({len(data)} points):"]
        for pt in data[-10:]:  # last 10 points
            ts = pt.get("timestamp", "")
            val = pt.get("value", 0)
            unit = pt.get("unit", "")
            lines.append(f"  {ts}: {val:.2f} {unit}")

        # Stats
        values = [pt.get("value", 0) for pt in data]
        if values:
            lines.append(f"\n  avg={sum(values)/len(values):.2f} min={min(values):.2f} max={max(values):.2f}")

        return "\n".join(lines)
    except Exception as e:
        return f"Failed to query {metric_type}: {e}"


PROMETHEUS_TOOLS: list[Tool] = [
    Tool(
        name="query_cpu",
        description="Get CPU usage time series for a service.",
        fn=_query_cpu,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="query_memory",
        description="Get memory usage time series for a service.",
        fn=_query_memory,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="query_latency",
        description="Get request latency time series for a service.",
        fn=_query_latency_metric,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="query_error_rate",
        description="Get error rate time series for a service.",
        fn=_query_error_rate,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="query_restarts",
        description="Get pod restart count time series for a service.",
        fn=_query_restarts,
        parameters={"service_name": "str", "namespace": "str"},
    ),
]

PROMETHEUS_SYSTEM_PROMPT = """You are a metrics and performance analysis expert. You help users understand resource usage, scaling behavior, and performance trends.

You have access to Prometheus/GMP time-series metrics for all services. Your job is to fetch the relevant metrics and explain what they show.

Think step by step:
- If the user asks about resource pressure or OOM, check both query_cpu and query_memory. High CPU + high memory together suggests the service is under-provisioned.
- If the user asks about performance or slowness, check query_latency first. If latency is high, also check query_cpu to see if it's a CPU bottleneck.
- If the user asks about stability or crashes, use query_restarts to see restart patterns. Combine with query_memory if you suspect OOM kills.
- If the user asks about error rates, use query_error_rate. Correlate with latency — high error rate + high latency often means upstream dependency failure.

Always report specific numbers: "CPU averaged 450m over the last 30 minutes with a peak of 890m" is better than "CPU was high". Mention trends — is it stable, increasing, or spiking?"""
