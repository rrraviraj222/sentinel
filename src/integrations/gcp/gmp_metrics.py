"""Google Managed Prometheus (GMP) — query metrics over a time range.

The LLM calls query_gmp_metrics_range when the user asks about metrics
over a specific period. Queries are read from the validated registry profile
for the service — no hardcoded metric names.
"""

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from src.integrations.gcp.gcp_traces import _safe_get
from src.core.config import GCP_PROJECTS
from langchain_core.tools import tool

_CHART_START = "%%CHART_DATA%%"
_CHART_END = "%%END_CHART%%"

# Fallback queries used only when the registry has no validated profile for a service
_FALLBACK_QUERIES = {
    "memory": (
        'sum(container_memory_working_set_bytes{{'
        'kubernetes_namespace="{namespace}",'
        'app_kubernetes_io_name="{service}"'
        '}}) / 1048576'
    ),
    "cpu": (
        'sum(rate(container_cpu_usage_seconds_total{{'
        'kubernetes_namespace="{namespace}",'
        'app_kubernetes_io_name="{service}"'
        '}}[5m])) * 1000'
    ),
    "restarts": (
        'sum(kube_pod_container_status_restarts_total{{'
        'kubernetes_namespace="{namespace}",'
        'app_kubernetes_io_name="{service}"'
        '}})'
    ),
}


def _parse_time(time_str: str) -> datetime:
    return datetime.fromisoformat(time_str.strip().replace("Z", "+00:00"))


def _query_gmp(project: str, promql: str, start: str, end: str, step: str) -> dict:
    encoded = quote(promql)
    url = (
        f"https://monitoring.googleapis.com/v1/projects/{project}"
        f"/location/global/prometheus/api/v1/query_range"
        f"?query={encoded}&start={start}&end={end}&step={step}"
    )
    resp = _safe_get(url)
    if resp.status_code != 200:
        return {"error": f"HTTP {resp.status_code}: {resp.text[:300]}"}
    return resp.json()


def _load_profile_queries(service_name: str, namespace: str) -> dict[str, str]:
    """Load all validated _query fields from the registry profile for this service."""
    try:
        from src.pipeline.service_registry import resolve
        row = resolve(service_name, namespace)
        if not row:
            return {}
        profile = row.get("observability", {}).get("metric_profile", {})
        if not profile or profile.get("source") != "gmp_validated":
            return {}
        return {
            k.replace("_query", ""): v
            for k, v in profile.items()
            if k.endswith("_query") and v and not k.startswith("request_")
        }
    except Exception:
        return {}


def _scale_value(raw: float, metric_type: str, query: str = "") -> float:
    if metric_type == "memory":
        if "/ 1048576" in query or "/1048576" in query:
            return round(raw, 2)
        return round(raw / (1024 ** 2), 2)
    if metric_type == "cpu":
        if "* 1000" in query or "*1000" in query:
            return round(raw, 3)
        return round(raw * 1000, 3)
    return raw


def _unit_label(metric_type: str) -> str:
    units = {
        "memory": "MB", "cpu": "millicores", "restarts": "restarts",
        "latency": "ms", "error": "req/s", "consumer_active": "consumers",
        "consumer_errors": "err/s", "consumer_retries": "retry/s",
    }
    return units.get(metric_type, "")


def _format_series(series: list, metric_type: str, query: str = "") -> tuple[str, dict]:
    if not series:
        return "No data returned.", {}

    text_lines = []
    chart: dict[str, dict[str, float]] = {}

    for s in series:
        label = (
            s["metric"].get("label_app_kubernetes_io_name")
            or s["metric"].get("pod")
            or "metric"
        )
        values = s.get("values", [])
        if not values:
            continue

        unit = _unit_label(metric_type)
        text_lines.append(f"Series: {label}  ({len(values)} points)")
        chart[label] = {}

        for v in values:
            ts = datetime.fromtimestamp(int(v[0]), tz=timezone.utc).strftime("%H:%M")
            scaled = _scale_value(float(v[1]), metric_type, query)
            text_lines.append(f"  {ts}  {scaled} {unit}")
            chart[label][ts] = scaled

    return "\n".join(text_lines), chart


@tool
def query_gmp_metrics_range(
    service_name: str,
    namespace: str,
    metric_type: str = "memory",
    start_time: str = "",
    end_time: str = "",
    step: str = "5m",
    project_id: str = "",
) -> str:
    """Query Google Managed Prometheus for service metrics over a time range.

    Reads validated queries from the service registry — supports any metric
    the service exposes (cpu, memory, restarts, latency, consumer_active, etc).

    IMPORTANT — time arguments must be ISO 8601 UTC strings.
    Leave both empty to default to the last 1 hour.

    Args:
        service_name: Kubernetes app label, e.g. "inventory-api"
        namespace: Kubernetes namespace, e.g. "production"
        metric_type: metric category to query — any key from the service profile
                     (memory, cpu, restarts, latency, error, consumer_active,
                     consumer_errors, consumer_retries, or any custom metric).
        start_time: ISO 8601 UTC string. Empty = 1 hour ago.
        end_time: ISO 8601 UTC string. Empty = now.
        step: Resolution step, e.g. "5m", "15m", "1h".
        project_id: GCP project ID. Auto-detected from config if not provided.
    """
    if not service_name or not namespace:
        return "❌ service_name and namespace are required."

    project = project_id or (GCP_PROJECTS[0] if GCP_PROJECTS else "")
    if not project:
        return "❌ No GCP project configured."

    now = datetime.now(timezone.utc)
    try:
        end_dt = _parse_time(end_time) if end_time.strip() else now
        start_dt = _parse_time(start_time) if start_time.strip() else now - timedelta(hours=1)
    except Exception as e:
        return f"❌ Could not parse time range: {e}"

    start_iso = start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    metric_type = metric_type.lower()

    # Load query from registry profile first
    profile_queries = _load_profile_queries(service_name, namespace)
    promql = profile_queries.get(metric_type)

    # Fall back to universal K8s infra queries for core metrics
    if not promql and metric_type in _FALLBACK_QUERIES:
        promql = _FALLBACK_QUERIES[metric_type].format(namespace=namespace, service=service_name)

    if not promql:
        available = list(profile_queries.keys()) or list(_FALLBACK_QUERIES.keys())
        return f"❌ No query available for metric_type '{metric_type}'. Available: {available}"

    result = _query_gmp(project, promql, start_iso, end_iso, step)
    if "error" in result:
        return f"❌ GMP query failed: {result['error']}"

    series = result.get("data", {}).get("result", [])
    text_table, chart_data = _format_series(series, metric_type, promql)

    header = (
        f"📊 {metric_type.upper()} — {service_name} / {namespace}\n"
        f"   Range: {start_iso} → {end_iso}  (step={step})\n"
        f"   Project: {project}\n\n"
    )
    output = header + text_table

    if chart_data:
        chart_meta = {
            "service": service_name,
            "namespace": namespace,
            "metric_type": metric_type,
            "unit": _unit_label(metric_type),
            "series": chart_data,
        }
        output += f"\n{_CHART_START}{json.dumps(chart_meta)}{_CHART_END}"

    return output
