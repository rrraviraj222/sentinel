"""Query Prometheus metrics for Kubernetes services."""

import os
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional
from langchain_core.tools import tool
import requests
from urllib.parse import quote

DEFAULT_PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus:9090")
_GCP_PROJECTS = [p.strip() for p in os.getenv("GCP_PROJECTS", "").split(",") if p.strip()]
_GCP_PROJECT_ID = _GCP_PROJECTS[0] if _GCP_PROJECTS else ""


def query_prometheus(query: str, prometheus_url: str = "http://prometheus:9090") -> Dict[str, Any]:
    """Execute a Prometheus query.
    
    Args:
        query: PromQL query string
        prometheus_url: Prometheus server URL
        
    Returns:
        Query result
    """
    
    encoded_query = quote(query)
    url = f"{prometheus_url}/api/v1/query?query={encoded_query}"
    
    resp = requests.get(url, timeout=15)
    
    if resp.status_code != 200:
        return {
            "status": "error",
            "error": f"HTTP {resp.status_code}: {resp.text[:200]}"
        }
    
    return resp.json()


def get_service_metrics_prometheus(
    service_name: str,
    namespace: str = "",
    prometheus_url: str = None,
    interval: str = "5m"
) -> Dict[str, Any]:
    """Get metrics for a service from Prometheus.
    
    Args:
        service_name: Service name (e.g., inventory-api)
        namespace: Kubernetes namespace
        prometheus_url: Prometheus server URL (uses PROMETHEUS_URL env var or default)
        interval: Time interval for rate calculations (e.g., '5m', '1m')
        
    Returns:
        Metrics dict
    """
    
    if prometheus_url is None:
        prometheus_url = DEFAULT_PROMETHEUS_URL
    
    metrics = {
        "service": service_name,
        "namespace": namespace,
        "timestamp": datetime.utcnow().isoformat(),
        "metrics": {}
    }
    
    svc_filter = f'app_kubernetes_io_name="{service_name}", kubernetes_namespace="{namespace}"'

    # Memory usage — process_resident_memory_bytes (confirmed in prometheus-server)
    memory_result = query_prometheus(
        f'sum(process_resident_memory_bytes{{{svc_filter}}})', prometheus_url
    )
    if memory_result.get("status") == "success":
        data = memory_result.get("data", {}).get("result", [])
        if data:
            memory_bytes = float(data[0]["value"][1])
            metrics["metrics"]["memory"] = {
                "bytes": memory_bytes,
                "mb": memory_bytes / (1024 * 1024),
                "labels": data[0]["metric"]
            }

    # CPU usage — rate of process_cpu_seconds_total in millicores
    cpu_result = query_prometheus(
        f'sum(rate(process_cpu_seconds_total{{{svc_filter}}}[{interval}])) * 1000', prometheus_url
    )
    if cpu_result.get("status") == "success":
        data = cpu_result.get("data", {}).get("result", [])
        if data:
            cpu_millicores = float(data[0]["value"][1])
            metrics["metrics"]["cpu"] = {
                "cores": cpu_millicores / 1000,
                "millicores": cpu_millicores,
                "labels": data[0]["metric"]
            }

    # Memory request limit from kube-state-metrics
    memory_request_result = query_prometheus(
        f'sum(kube_pod_container_resource_requests{{kubernetes_namespace="{namespace}", pod=~".*{service_name}.*", resource="memory"}})',
        prometheus_url
    )
    if memory_request_result.get("status") == "success":
        data = memory_request_result.get("data", {}).get("result", [])
        if data:
            memory_req_bytes = float(data[0]["value"][1])
            metrics["metrics"]["memory_request"] = {
                "bytes": memory_req_bytes,
                "mb": memory_req_bytes / (1024 * 1024),
                "labels": data[0]["metric"]
            }

    # CPU request limit from kube-state-metrics
    cpu_request_result = query_prometheus(
        f'sum(kube_pod_container_resource_requests{{kubernetes_namespace="{namespace}", pod=~".*{service_name}.*", resource="cpu"}}) * 1000',
        prometheus_url
    )
    if cpu_request_result.get("status") == "success":
        data = cpu_request_result.get("data", {}).get("result", [])
        if data:
            cpu_req_millicores = float(data[0]["value"][1])
            metrics["metrics"]["cpu_request"] = {
                "cores": cpu_req_millicores / 1000,
                "millicores": cpu_req_millicores,
                "labels": data[0]["metric"]
            }

    # Restarts
    restarts_result = query_prometheus(
        f'sum(increase(kube_pod_container_status_restarts_total{{kubernetes_namespace="{namespace}", pod=~".*{service_name}.*"}}[5m]))',
        prometheus_url
    )
    if restarts_result.get("status") == "success":
        data = restarts_result.get("data", {}).get("result", [])
        if data:
            metrics["metrics"]["restarts"] = {
                "value": float(data[0]["value"][1]),
                "labels": data[0]["metric"]
            }

    return metrics


@tool
def get_prometheus_service_metrics(
    service_name: str,
    namespace: str = "",
    prometheus_url: str = None,
    interval: str = "5m"
) -> str:
    """Get Kubernetes service metrics from Prometheus.
    
    Args:
        service_name: Kubernetes service name (e.g., inventory-api)
        namespace: Kubernetes namespace (default: production)
        prometheus_url: Prometheus server URL. If not provided, uses PROMETHEUS_URL env var or http://prometheus:9090
        interval: Time interval for rate calculations (default: 5m)
    
    Returns:
        Formatted metrics summary
    
    Examples:
        # Using default (from env or http://prometheus:9090)
        get_prometheus_service_metrics("inventory-api", "production")
        
        # Using localhost (after port-forward)
        get_prometheus_service_metrics("inventory-api", "production", "http://localhost:9090")
        
        # Using external URL
        get_prometheus_service_metrics("inventory-api", "production", "https://prometheus.example.com")
    """
    
    if prometheus_url is None:
        prometheus_url = DEFAULT_PROMETHEUS_URL
    
    metrics = get_service_metrics_prometheus(service_name, namespace, prometheus_url, interval)
    
    output = f"\n📊 Prometheus Metrics — {service_name} in {namespace}\n"
    output += "─" * 60 + "\n\n"
    
    m = metrics.get("metrics", {})
    
    if "cpu" in m:
        cpu_mc = m["cpu"]["millicores"]
        cpu_req = m.get("cpu_request", {}).get("millicores", 0)
        cpu_pct = (cpu_mc / cpu_req * 100) if cpu_req > 0 else 0
        output += f"CPU Usage: {cpu_mc:.0f}m"
        if cpu_req > 0:
            output += f" / {cpu_req:.0f}m ({cpu_pct:.1f}%)"
        output += "\n"
    
    if "memory" in m:
        mem_mb = m["memory"]["mb"]
        mem_req = m.get("memory_request", {}).get("mb", 0)
        mem_pct = (mem_mb / mem_req * 100) if mem_req > 0 else 0
        output += f"Memory Usage: {mem_mb:.0f}Mi"
        if mem_req > 0:
            output += f" / {mem_req:.0f}Mi ({mem_pct:.1f}%)"
        output += "\n"
    
    if "restarts" in m:
        output += f"Restarts: {int(m['restarts']['value'])}\n"
    
    output += "\n" + "─" * 60 + "\n"
    
    return output


if __name__ == "__main__":
    result = get_prometheus_service_metrics("inventory-api", "production")
