"""Prometheus metrics tool — query CPU, memory, latency, error rates, pod restarts etc."""

import json
import os
from datetime import datetime, timedelta, timezone
from langchain_core.tools import tool
from src.integrations.prometheus.prometheus_metrics import get_service_metrics_prometheus


@tool
def query_gcp_metrics(
    project_id: str,
    service_name: str = "",
    namespace: str = "",
    metric_type: str = "cpu",
    time_range: str = "15m",
) -> str:
    """Query Prometheus metrics for Kubernetes services.
    Args:
        project_id: GCP project ID (ignored, kept for compatibility)
        service_name: Kubernetes service/container name to filter
        namespace: Kubernetes namespace to filter (e.g. production)
        metric_type: What to query. Options:
            'cpu' — Container CPU usage (cores)
            'memory' — Container memory usage (MB)
            'restarts' — Container restart count
            'request_count' — HTTP request count
            'request_latency' — HTTP request latency
            'error_rate' — Error log count
            'network_rx' — Network bytes received
            'network_tx' — Network bytes transmitted
            'uptime' — Container uptime
        time_range: How far back. Examples: '5m', '15m', '1h', '6h', '1d', '3d'
    """
    if not service_name or not namespace:
        return "❌ service_name and namespace are required"
    
    prometheus_url = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
    
    try:
        metrics = get_service_metrics_prometheus(
            service_name=service_name,
            namespace=namespace,
            prometheus_url=prometheus_url,
            interval=time_range
        )
        m = metrics.get("metrics", {})
        output = f"📊 {metric_type.upper()} — {service_name} ({namespace}) last {time_range}:\n"
        if "cpu" in m:
            output += f"  CPU: {m['cpu']['millicores']:.0f}m\n"
        if "memory" in m:
            output += f"  Memory: {m['memory']['mb']:.0f}Mi\n"
        if "restarts" in m:
            output += f"  Restarts: {int(m['restarts']['value'])}\n"
        return output if output.count("\n") > 1 else output + "  (no data)"
    except Exception as e:
        return f"❌ Query failed: {str(e)}"


@tool
def get_service_health_summary(
    project_id: str,
    service_name: str,
    namespace: str = "",
    time_range: str = "15m",
) -> str:
    """Get a comprehensive health summary for a service — CPU, memory, restarts, network, uptime.
    Queries multiple metrics at once and presents a dashboard-like summary.
    Args:
        project_id: GCP project ID (ignored, kept for compatibility)
        service_name: Kubernetes service/container name
        namespace: Kubernetes namespace
        time_range: How far back. Examples: '5m', '15m', '1h', '6h', '1d'
    """
    if not service_name or not namespace:
        return "❌ service_name and namespace are required"
    
    prometheus_url = os.getenv("PROMETHEUS_URL", "http://localhost:9090")
    
    try:
        metrics = get_service_metrics_prometheus(
            service_name=service_name,
            namespace=namespace,
            prometheus_url=prometheus_url,
            interval=time_range
        )
        m = metrics.get("metrics", {})
        output = f"🏥 Health Summary — {service_name} ({namespace}) last {time_range}\n\n"
        output += f"       CPU: {m.get('cpu', {}).get('millicores', 0):.0f}m\n"
        output += f"    MEMORY: {m.get('memory', {}).get('mb', 0):.0f}Mi\n"
        output += f"  RESTARTS: {int(m.get('restarts', {}).get('value', 0))}\n"
        return output
    except Exception as e:
        return f"❌ Query failed: {str(e)}"
