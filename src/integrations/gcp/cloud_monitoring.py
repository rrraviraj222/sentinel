"""
GCP Cloud Monitoring Metrics
==============================
Third-tier metrics fallback after Prometheus and GMP.
Queries the Cloud Monitoring API (v3) for container/pod metrics.
Returns normalized Prometheus-compatible format.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from src.common.logger import get_logger
from src.core.config import GCP_PROJECTS

logger = get_logger()

_BASE_URL = "https://monitoring.googleapis.com/v3/projects"

# Cloud Monitoring metric types -> Prometheus-compatible name
_CM_METRICS = {
    "memory":   "kubernetes.io/container/memory/used_bytes",
    "cpu":      "kubernetes.io/container/cpu/core_usage_time",
    "restarts": "kubernetes.io/container/restart_count",
}

# Scale raw Cloud Monitoring values to match Prometheus conventions
_CM_SCALE = {
    "memory":   lambda v: v / (1024 * 1024),   # bytes -> MB
    "cpu":      lambda v: v * 1000,             # cores -> millicores
    "restarts": lambda v: v,
}


# ── Public API ────────────────────────────────────────────────────────────────

def query_range_metrics(
    service: str,
    namespace: str,
    start_time: str,
    end_time: str,
    step: str = "60s",
    project: str = "",
) -> dict:
    """
    Query Cloud Monitoring for a time range.
    Returns normalized Prometheus-compatible shape.
    """
    project = project or (GCP_PROJECTS[0] if GCP_PROJECTS else "")
    if not project:
        return _error("no GCP project configured")

    results = []
    for metric_key, cm_type in _CM_METRICS.items():
        series = _fetch_time_series(project, cm_type, service, namespace, start_time, end_time, step)
        if series:
            results.append(_to_prometheus_series(metric_key, service, namespace, series, _CM_SCALE[metric_key]))

    return _success(results, service, namespace) if results else _empty(service, namespace)


def query_point_metrics(
    service: str,
    namespace: str,
    lookback_minutes: int = 5,
    project: str = "",
) -> dict:
    """
    Query Cloud Monitoring for a single point-in-time snapshot.
    Returns normalized Prometheus-compatible shape.
    """
    now = datetime.now(timezone.utc)
    start = (now - timedelta(minutes=lookback_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return query_range_metrics(service, namespace, start, end, step="60s", project=project)


def normalize_to_prometheus_shape(
    raw_result: dict,
    source: str = "cloud_monitoring",
) -> dict:
    """
    Normalize any Cloud Monitoring response to the standard contract:
    {status, source, data: {result: [...]}, warning?, error?}
    """
    if not raw_result:
        return _error("empty response")

    if "error" in raw_result:
        return {
            "status": "error",
            "source": source,
            "data": {"result": []},
            "error": raw_result["error"],
        }

    series = raw_result.get("data", {}).get("result", [])
    if series:
        return {"status": "success", "source": source, "data": {"result": series}}

    return {
        "status": "success",
        "source": source,
        "data": {"result": []},
        "warning": "cloud_monitoring_empty_result",
    }


# ── Internal helpers ──────────────────────────────────────────────────────────

def _fetch_time_series(
    project: str,
    metric_type: str,
    service: str,
    namespace: str,
    start_time: str,
    end_time: str,
    step: str,
) -> list[list]:
    """Fetch a single metric type. Returns [[unix_ts, value], ...] or []."""
    try:
        from src.integrations.gcp.gcp_traces import _safe_get
        from urllib.parse import quote

        interval_seconds = _parse_step_seconds(step)

        # Try multiple filter strategies — Cloud Monitoring is strict about label matching
        filters_to_try = [
            # Strategy 1: exact container name match (works if service == container name)
            f'metric.type="{metric_type}" AND resource.labels.namespace_name="{namespace}" AND resource.labels.container_name="{service}"',
            # Strategy 2: regex match on container_name (covers -api, -compute, -gateway variants)
            f'metric.type="{metric_type}" AND resource.labels.namespace_name="{namespace}" AND resource.labels.container_name=monitoring.regex.full_match("{service}.*")',
            # Strategy 3: regex match on pod_name
            f'metric.type="{metric_type}" AND resource.labels.namespace_name="{namespace}" AND resource.labels.pod_name=monitoring.regex.full_match("{service}.*")',
            # Strategy 4: all containers in namespace (broadest — filter client-side)
            f'metric.type="{metric_type}" AND resource.labels.namespace_name="{namespace}"',
        ]

        for metric_filter in filters_to_try:
            url = (
                f"{_BASE_URL}/{project}/timeSeries"
                f"?filter={quote(metric_filter)}"
                f"&interval.startTime={start_time}"
                f"&interval.endTime={end_time}"
                f"&aggregation.alignmentPeriod={interval_seconds}s"
                f"&aggregation.perSeriesAligner=ALIGN_MEAN"
                f"&aggregation.crossSeriesReducer=REDUCE_SUM"
                f"&aggregation.groupByFields=resource.labels.container_name"
            )

            resp = _safe_get(url)
            if resp.status_code != 200:
                logger.debug(f"[CLOUD MONITORING QUERY ERROR] {metric_type}: HTTP {resp.status_code}")
                continue

            time_series = resp.json().get("timeSeries", [])
            if not time_series:
                continue

            # For strategy 4, filter client-side to service-related containers
            service_lower = service.lower()
            relevant = [
                ts for ts in time_series
                if service_lower in ts.get("resource", {}).get("labels", {}).get("container_name", "").lower()
                or service_lower in ts.get("resource", {}).get("labels", {}).get("pod_name", "").lower()
            ] or time_series  # if no match, use all (strategy 1/2/3 already filtered)

            # Aggregate all matching series into one
            all_points: dict[float, float] = {}
            for series in relevant:
                for point in series.get("points", []):
                    ts_str = point.get("interval", {}).get("endTime", "")
                    val = (
                        point.get("value", {}).get("doubleValue")
                        or point.get("value", {}).get("int64Value")
                        or 0
                    )
                    if ts_str:
                        try:
                            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                            ts_unix = dt.timestamp()
                            all_points[ts_unix] = all_points.get(ts_unix, 0) + float(val)
                        except Exception:
                            pass

            if all_points:
                logger.debug(f"[CLOUD MONITORING] {metric_type}: {len(all_points)} points via filter strategy")
                return sorted([[ts, str(v)] for ts, v in all_points.items()], key=lambda x: x[0])

        return []

    except Exception as e:
        logger.debug(f"[CLOUD MONITORING QUERY ERROR] {metric_type}: {e}")
        return []


def _to_prometheus_series(
    metric_key: str,
    service: str,
    namespace: str,
    raw_values: list[list],
    scale_fn,
) -> dict:
    """Convert raw [ts, val] pairs to Prometheus series format with scaling."""
    scaled = [[ts, str(scale_fn(float(val)))] for ts, val in raw_values]
    return {
        "metric": {
            "__name__": metric_key,
            "service": service,
            "namespace": namespace,
            "source": "cloud_monitoring",
        },
        "values": scaled,
    }


def _success(results: list, service: str, namespace: str) -> dict:
    logger.info(f"[CLOUD MONITORING QUERY SUCCESS] service={service} namespace={namespace} series={len(results)}")
    return {"status": "success", "source": "cloud_monitoring", "data": {"result": results}}


def _empty(service: str, namespace: str) -> dict:
    logger.info(f"[CLOUD MONITORING QUERY EMPTY] service={service} namespace={namespace}")
    return {
        "status": "success",
        "source": "cloud_monitoring",
        "data": {"result": []},
        "warning": "cloud_monitoring_empty_result",
    }


def _error(msg: str) -> dict:
    logger.warning(f"[CLOUD MONITORING QUERY ERROR] {msg}")
    return {"status": "error", "source": "cloud_monitoring", "data": {"result": []}, "error": msg}


def _parse_step_seconds(step: str) -> int:
    step = step.strip().lower()
    try:
        if step.endswith("s"):
            return int(step[:-1])
        if step.endswith("m"):
            return int(step[:-1]) * 60
        if step.endswith("h"):
            return int(step[:-1]) * 3600
        return int(step)
    except ValueError:
        return 60
