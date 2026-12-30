"""
Metrics Signals for T0 Detection
==================================
Fetches metrics from Prometheus (local) -> GMP -> Cloud Monitoring.
Detects anomalies: CPU spikes, memory spikes, latency, restarts.
Never crashes — returns degraded status if all backends fail.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote
import os
import requests

from src.common.logger import get_logger
from src.incidents.incident_config import (
    get_metric_threshold,
    get_range_threshold,
    get_service_threshold,
    get_latency_percentile_config,
)
from src.core.config import PROMETHEUS_URL as _CONFIG_PROMETHEUS_URL, DEFAULT_NAMESPACE as _CONFIG_NAMESPACE, GCP_PROJECTS as _GCP_PROJECTS
from src.pipeline.metric_vocab import ANOMALY_CATEGORIES, ANOMALY_HEURISTIC

logger = get_logger()

_GCP_PROJECT_ID = _GCP_PROJECTS[0] if _GCP_PROJECTS else ""


# =========================================================
# HELPERS
# =========================================================

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    """Return ISO 8601 UTC string with Z suffix (GMP-compatible)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


# =========================================================
# INCIDENT EVENT FACTORY
# =========================================================

def metric_to_incident_event(
    service: str,
    timestamp: str,
    signal_type: str,
    message: str,
    severity: str = "WARNING",
    value: float | None = None,
    threshold: float | None = None,
    metadata: dict | None = None,
) -> dict:
    return {
        "timestamp":   timestamp,
        "service":     service,
        "severity":    severity,
        "message":     message,
        "signal_type": signal_type,
        "trace_id":    "",
        "metadata": {
            "source":    "metric",
            "value":     value,
            "threshold": threshold,
            **(metadata or {}),
        },
    }


# =========================================================
# ANOMALY DETECTION (point-in-time)
# =========================================================

def detect_metric_anomalies(
    service_name: str,
    metrics: dict,
    timestamp: str | None = None,
) -> list[dict]:
    ts = timestamp or _iso(_now())
    events: list[dict] = []

    memory_mb     = _safe_float(metrics.get("memory_mb") or metrics.get("memory") or 0)
    memory_lim    = _safe_float(metrics.get("memory_limit_mb") or metrics.get("memory_limit") or 0)
    cpu_m         = _safe_float(metrics.get("cpu_m") or metrics.get("cpu") or 0)
    cpu_req       = _safe_float(metrics.get("cpu_request_m") or metrics.get("cpu_request") or 0)
    restarts      = _safe_float(metrics.get("restarts") or 0)
    latency_ms    = _safe_float(metrics.get("latency_ms") or metrics.get("p95_latency_ms") or metrics.get("latency") or 0)
    error_rate    = _safe_float(metrics.get("error_rate") or metrics.get("errors_per_minute") or 0)

    mem_spike  = get_service_threshold(service_name, "memory_spike_ratio",         0.90)
    mem_warn   = get_service_threshold(service_name, "memory_warning_ratio",        0.80)
    cpu_spike  = get_service_threshold(service_name, "cpu_spike_ratio",             2.0)
    cpu_warn   = get_service_threshold(service_name, "cpu_warning_ratio",           1.5)
    rst_spike  = get_service_threshold(service_name, "restart_spike_count",         3)
    rst_warn   = get_service_threshold(service_name, "restart_warning_count",       1)
    lat_spike  = get_service_threshold(service_name, "latency_spike_ms",            3000)
    lat_warn   = get_service_threshold(service_name, "latency_warning_ms",          1000)
    err_spike  = get_metric_threshold("error_rate_spike_per_min",   50)
    err_warn   = get_metric_threshold("error_rate_warning_per_min", 10)

    if memory_lim > 0:
        ratio = memory_mb / memory_lim
        if ratio >= mem_spike:
            events.append(metric_to_incident_event(
                service=service_name, timestamp=ts,
                signal_type="memory_spike", severity="ERROR",
                value=memory_mb, threshold=memory_lim * mem_spike,
                message=f"Memory usage high: {memory_mb:.0f}Mi / {memory_lim:.0f}Mi ({ratio * 100:.0f}%)",
            ))
        elif ratio >= mem_warn:
            events.append(metric_to_incident_event(
                service=service_name, timestamp=ts,
                signal_type="memory_warning", severity="WARNING",
                value=memory_mb, threshold=memory_lim * mem_warn,
                message=f"Memory usage elevated: {memory_mb:.0f}Mi / {memory_lim:.0f}Mi ({ratio * 100:.0f}%)",
            ))

    if cpu_req > 0:
        ratio = cpu_m / cpu_req
        if ratio >= cpu_spike:
            events.append(metric_to_incident_event(
                service=service_name, timestamp=ts,
                signal_type="cpu_spike", severity="ERROR",
                value=cpu_m, threshold=cpu_req * cpu_spike,
                message=f"CPU usage spike: {cpu_m:.0f}m / {cpu_req:.0f}m request ({ratio * 100:.0f}%)",
            ))
        elif ratio >= cpu_warn:
            events.append(metric_to_incident_event(
                service=service_name, timestamp=ts,
                signal_type="cpu_warning", severity="WARNING",
                value=cpu_m, threshold=cpu_req * cpu_warn,
                message=f"CPU usage elevated: {cpu_m:.0f}m / {cpu_req:.0f}m request ({ratio * 100:.0f}%)",
            ))

    if restarts >= rst_spike:
        events.append(metric_to_incident_event(
            service=service_name, timestamp=ts,
            signal_type="restart_spike", severity="ERROR",
            value=restarts, threshold=rst_spike,
            message=f"Pod restart spike detected: {int(restarts)} restarts",
        ))
    elif restarts >= rst_warn:
        events.append(metric_to_incident_event(
            service=service_name, timestamp=ts,
            signal_type="pod_restart", severity="WARNING",
            value=restarts, threshold=rst_warn,
            message=f"Pod restart detected: {int(restarts)} restart(s)",
        ))

    if latency_ms >= lat_spike:
        events.append(metric_to_incident_event(
            service=service_name, timestamp=ts,
            signal_type="latency_spike", severity="ERROR",
            value=latency_ms, threshold=lat_spike,
            message=f"Latency spike detected: {latency_ms:.0f}ms",
        ))
    elif latency_ms >= lat_warn:
        events.append(metric_to_incident_event(
            service=service_name, timestamp=ts,
            signal_type="latency_warning", severity="WARNING",
            value=latency_ms, threshold=lat_warn,
            message=f"Latency elevated: {latency_ms:.0f}ms",
        ))

    if error_rate >= err_spike:
        events.append(metric_to_incident_event(
            service=service_name, timestamp=ts,
            signal_type="error_rate_spike", severity="ERROR",
            value=error_rate, threshold=err_spike,
            message=f"Error rate spike detected: {error_rate:.0f}/min",
        ))
    elif error_rate >= err_warn:
        events.append(metric_to_incident_event(
            service=service_name, timestamp=ts,
            signal_type="error_rate_warning", severity="WARNING",
            value=error_rate, threshold=err_warn,
            message=f"Error rate elevated: {error_rate:.0f}/min",
        ))

    return events


# =========================================================
# FETCH METRICS (point-in-time, 3-tier)
# =========================================================

def _trigger_background_enrichment(service_name: str, namespace: str,
                                   start_time: str = "", end_time: str = "") -> None:
    """Fire-and-forget: enrich metric profile for a new/unknown service.
    Passes the investigation window so metrics are validated against the
    incident period rather than the current live window.
    """
    import threading
    import time
    import hashlib

    def _run():
        stagger = (int(hashlib.md5(service_name.encode()).hexdigest(), 16) % 30) / 10.0
        time.sleep(stagger)
        try:
            from src.pipeline.service_registry import enrich_observability
            enrich_observability(namespace, service_filter=[service_name],
                                 start_time=start_time, end_time=end_time)
            logger.info(f"[METRIC PROFILE ENRICHED] background enrichment complete for {service_name}")
        except Exception as e:
            logger.warning(f"[METRIC PROFILE ENRICHED] background enrichment failed for {service_name}: {e}")

    t = threading.Thread(target=_run, daemon=True)
    t.start()


def fetch_metric_events_for_service(
    service_name: str,
    namespace: str = "",
    time_range: str = "15m",
) -> list[dict]:
    """Fetch point-in-time metrics. Tries Prometheus -> GMP -> Cloud Monitoring."""
    ns = namespace or _CONFIG_NAMESPACE

    metrics = _try_prometheus_point(service_name, ns, time_range)

    if metrics is None:
        metrics = _try_gmp_point(service_name, ns)
    if metrics is None:
        logger.warning(f"[OBSERVABILITY DEGRADED] No metrics available for {service_name}")
        return []

    return detect_metric_anomalies(
        service_name=service_name,
        metrics=metrics,
        timestamp=_iso(_now()),
    )


def _try_prometheus_point(service_name: str, namespace: str, time_range: str) -> dict | None:
    try:
        from src.integrations.prometheus.prometheus_metrics import get_service_metrics_prometheus
        resp = get_service_metrics_prometheus(
            service_name=service_name,
            namespace=namespace,
            interval=time_range,
        )
        m = resp.get("metrics", {})
        if not m:
            return None
        logger.info(f"[PROM] Metrics from local Prometheus for {service_name}")
        return {
            "memory_mb":       m.get("memory", {}).get("mb", 0),
            "memory_limit_mb": m.get("memory_request", {}).get("mb", 0),
            "cpu_m":           m.get("cpu", {}).get("millicores", 0),
            "cpu_request_m":   m.get("cpu_request", {}).get("millicores", 0),
            "restarts":        m.get("restarts", {}).get("value", 0),
        }
    except Exception as e:
        if "connection refused" in str(e).lower() or "max retries" in str(e).lower():
            logger.info(f"[PROM FALLBACK TO GMP] Prometheus unreachable for {service_name}")
        else:
            logger.warning(f"[PROM FALLBACK TO GMP] Prometheus error for {service_name}: {e}")
        return None


def _try_gmp_point(service_name: str, namespace: str,
                   start_time: str = "", end_time: str = "") -> dict | None:
    try:
        from src.core.rate_limiter import query_gmp_safe
        from src.pipeline.metric_discovery import build_promql_from_profile
        from src.pipeline.service_registry import _all_rows

        now = _now()
        start = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        end = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        rows = _all_rows(namespace)
        profile = (rows.get(service_name) or {}).get("observability", {}).get("metric_profile", {})

        if not profile or profile.get("source") != "gmp_validated":
            # FIX #1: Always pass start_time/end_time to background enrichment
            # so profile validation uses the investigation window, not current time
            _trigger_background_enrichment(service_name, namespace,
                                           start_time=start_time, end_time=end_time)

        # Read ALL validated queries from the profile dynamically — no hardcoded key list
        metric_map = {
            k.replace("_query", ""): v
            for k, v in profile.items()
            if k.endswith("_query") and v and not k.startswith("request_")
        }

        # K8s infra fallbacks only for core metrics absent from profile
        if "memory" not in metric_map:
            metric_map["memory"] = f'sum(container_memory_working_set_bytes{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}}) / 1048576'
        if "cpu" not in metric_map:
            metric_map["cpu"] = f'sum(rate(container_cpu_usage_seconds_total{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}}[5m])) * 1000'
        if "restarts" not in metric_map:
            metric_map["restarts"] = f'sum(kube_pod_container_status_restarts_total{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}}'
        
        # FIX #2: Add consumer metrics for RabbitMQ/message queue diagnostics
        # These help identify message backlog and processing problems
        if "consumer_active" not in metric_map:
            metric_map["consumer_active"] = f'sum(rabbitmq_consumers{{queue_vhost="/",kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}})'
        if "queue_depth" not in metric_map:
            metric_map["queue_depth"] = f'sum(rabbitmq_queue_messages_ready{{queue_vhost="/",kubernetes_namespace="{namespace}"}})'
        if "processing_latency_p95" not in metric_map:
            metric_map["processing_latency_p95"] = f'histogram_quantile(0.95, sum(rate(message_processing_duration_seconds_bucket{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}}[5m])) by (le))'
        if "consumer_error_rate" not in metric_map:
            metric_map["consumer_error_rate"] = f'sum(rate(rabbitmq_messages_failed{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}}[5m]))'

        metrics = {}
        for key, promql in metric_map.items():
            result = query_gmp_safe(_GCP_PROJECT_ID, promql, start, end, "5m")
            if result.get("status") in ("success",):
                series = result.get("data", {}).get("result", [])
                if series and series[0].get("values"):
                    metrics[key] = float(series[0]["values"][-1][1])

        if metrics:
            logger.info(f"[GMP QUERY SUCCESS] point metrics for {service_name}")
            return metrics

        logger.info(f"[GMP QUERY EMPTY] no point metrics for {service_name}/{namespace}")
        return None

    except Exception as e:
        logger.warning(f"[GMP QUERY ERROR] point query failed for {service_name}: {e}")
        return None


def fetch_metric_events_for_services(
    services: list[str],
    namespace: str = "",
    time_range: str = "15m",
) -> list[dict]:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    events: list[dict] = []
    if not services:
        return events

    with ThreadPoolExecutor(max_workers=min(len(services), 4)) as pool:
        futures = {
            pool.submit(fetch_metric_events_for_service, svc, namespace, time_range): svc
            for svc in services
        }
        for future in as_completed(futures):
            try:
                events.extend(future.result())
            except Exception:
                continue
    return events


# =========================================================
# RANGE QUERY (3-tier: Prometheus -> GMP -> Cloud Monitoring)
# =========================================================

def _build_queries(service_name: str, namespace: str,
                   start_time: str = "", end_time: str = "") -> dict[str, str]:
    """
    Build PromQL queries for a service from its validated registry profile.
    All _query fields are read dynamically — no hardcoded metric key list.
    Falls back to 3 universal K8s infra queries only when profile is absent.
    start_time/end_time: passed to background enrichment so validation uses
    the investigation window.
    """
    try:
        from src.pipeline.service_registry import _all_rows

        rows = _all_rows(namespace)
        profile = rows.get(service_name, {}).get("observability", {}).get("metric_profile", {})

        if profile and profile.get("source") == "gmp_validated":
            queries = {
                k.replace("_query", ""): v
                for k, v in profile.items()
                if k.endswith("_query") and v and not k.startswith("request_")
            }
            if queries:
                logger.info(f"[METRIC PROFILE USED] service={service_name} queries={list(queries.keys())}")
                return queries

        # Profile missing or incomplete — trigger background enrichment for next time
        logger.info(f"[METRIC PROFILE MISSING] {service_name} — triggering background enrichment")
        _trigger_background_enrichment(service_name, namespace, start_time=start_time, end_time=end_time)

    except Exception as e:
        logger.debug(f"[METRIC PROFILE FALLBACK] {service_name}: {e}")

    # Last-resort fallback: 3 universal K8s infra metrics (exist for every pod)
    logger.debug(f"[METRIC PROFILE FALLBACK] using K8s infra defaults for {service_name}")
    return {
        "memory": f'sum(container_memory_working_set_bytes{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}}) / 1048576',
        "cpu":    f'sum(rate(container_cpu_usage_seconds_total{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}}[5m])) * 1000',
        "restarts": f'sum(kube_pod_container_status_restarts_total{{kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service_name}"}})',
    }

def query_prometheus_range(
    query: str,
    start_time: str,
    end_time: str,
    step: str = "30s",
    prometheus_url: str | None = None,
    service: str = "",
    namespace: str = "",
    incident_time: str = "",
) -> dict:
    """Query range data via observability router: Prometheus -> GMP -> Cloud Monitoring."""
    from src.incidents.observability_router import route_metrics_query

    # Build cache key from query + time window to deduplicate identical requests
    cache_key = f"{query}|{start_time}|{end_time}|{step}"

    return route_metrics_query(
        incident_time=incident_time,
        prometheus_fn=lambda: _try_prometheus_range(query, start_time, end_time, step, prometheus_url),
        gmp_fn=lambda: _try_gmp_range(query, start_time, end_time, step),
        cloud_monitoring_fn=lambda: _try_cloud_monitoring_range(service, namespace, start_time, end_time, step),
        cache_key=cache_key,
    )


def _try_prometheus_range(
    query: str, start_time: str, end_time: str, step: str, prometheus_url: str | None
) -> dict:
    url_base = prometheus_url or os.getenv("PROMETHEUS_URL") or _CONFIG_PROMETHEUS_URL
    url = (
        f"{url_base}/api/v1/query_range"
        f"?query={quote(query)}"
        f"&start={quote(start_time)}"
        f"&end={quote(end_time)}"
        f"&step={step}"
    )
    try:
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200:
            return {"status": "error", "source": "prometheus", "data": {"result": []}, "error": f"HTTP {resp.status_code}"}
        return {**resp.json(), "source": "prometheus"}
    except requests.ConnectionError:
        return {"status": "error", "source": "prometheus", "data": {"result": []}, "error": "connection_refused"}
    except Exception as e:
        return {"status": "error", "source": "prometheus", "data": {"result": []}, "error": str(e)}


def _try_gmp_range(query: str, start_time: str, end_time: str, step: str) -> dict:
    """Route GMP range query through rate limiter.
    Uses batched query for windows > 60 minutes to avoid 429 quota errors.
    """
    from src.core.rate_limiter import query_gmp_safe, query_gmp_batched
    try:
        from src.core.time_window_manager import _to_utc
        total_minutes = int((_to_utc(end_time) - _to_utc(start_time)).total_seconds() / 60)
    except Exception:
        total_minutes = 0

    if total_minutes > 60:
        result = query_gmp_batched(_GCP_PROJECT_ID, query, start_time, end_time, step)
    else:
        result = query_gmp_safe(_GCP_PROJECT_ID, query, start_time, end_time, step)

    # Normalize degraded/partial to error shape so observability_router handles it
    if result.get("status") in ("degraded", "partial"):
        if result.get("data", {}).get("result"):
            # Partial — has some data, treat as success with warning
            result["status"] = "success"
            result["warning"] = result.get("reason", "partial_gmp_data")
        else:
            return {"status": "error", "source": "gmp", "data": {"result": []}, "error": result.get("reason", "quota_exceeded")}
    return result


def _try_cloud_monitoring_range(service: str, namespace: str, start_time: str, end_time: str, step: str) -> dict:
    """Try Cloud Monitoring as third-tier fallback."""
    try:
        from src.integrations.gcp.cloud_monitoring import query_range_metrics
        return query_range_metrics(
            service=service, namespace=namespace,
            start_time=start_time, end_time=end_time, step=step,
        )
    except Exception as e:
        logger.warning(f"[CLOUD MONITORING QUERY ERROR] {e}")
        return {"status": "error", "source": "cloud_monitoring", "data": {"result": []}, "error": str(e)}


# =========================================================
# RANGE-BASED ANOMALY DETECTION
# =========================================================

def _extract_series_values(result: dict) -> list[tuple[float, float]]:
    series = result.get("data", {}).get("result", [])
    if not series:
        return []
    return [
        (float(ts), float(val))
        for ts, val in series[0].get("values", [])
        if val not in ("NaN", "Inf", "-Inf")
    ]


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[len(s) // 2]


_range_key_cache: dict[str, str] = {}  # key_name -> category


def _classify_range_keys(keys: list[str], service: str) -> dict[str, str]:
    """
    Use LLM to classify metric key names (e.g. 'consumer_active', 'memory', 'latency')
    into anomaly detection categories. Results cached for the process lifetime.
    """
    uncached = [k for k in keys if k not in _range_key_cache]
    if not uncached:
        return {k: _range_key_cache[k] for k in keys}

    try:
        from langchain_core.prompts import ChatPromptTemplate
        from pydantic import BaseModel, Field
        from src.core.llm import get_chat_llm

        class KeyCategory(BaseModel):
            key: str
            category: str = Field(description=" | ".join(ANOMALY_CATEGORIES))

        class KeyClassification(BaseModel):
            items: list[KeyCategory]

        prompt = ChatPromptTemplate.from_messages([
            ("system", """Classify each metric key name into an anomaly detection category.
Return exactly one entry per key.

Categories:
- memory: memory usage in MB or bytes
- cpu: CPU usage in millicores or seconds
- restarts: pod/container restart counts
- latency: request or response latency (histogram, percentile, duration)
- error: error counts or rates (http 5xx, grpc errors, failed requests)
- error_rate: alias for error
- consumer_active: active message consumer count
- consumer_errors: failed message processing rate
- consumer_retries: message retry/redelivery rate
- skip: not useful for anomaly detection"""),
            ("human", "Service: {service}\nClassify these {count} keys:\n{keys}"),
        ])

        llm = get_chat_llm().with_structured_output(KeyClassification)
        result: KeyClassification = (prompt | llm).invoke({
            "service": service,
            "count": len(uncached),
            "keys": "\n".join(uncached),
        })
        for item in result.items:
            _range_key_cache[item.key] = item.category
    except Exception as e:
        logger.debug(f"[RANGE KEY CLASSIFY] LLM failed: {e} — using key name heuristic")
        for k in uncached:
            kl = k.lower()
            matched = "skip"
            for fragment, category in ANOMALY_HEURISTIC:
                if fragment in kl:
                    matched = category
                    break
            _range_key_cache[k] = matched

    return {k: _range_key_cache.get(k, "skip") for k in keys}


def _calculate_optimal_step(start_time: str, end_time: str) -> str:
    """Calculate optimal query step based on time window.
    Aims for max 100 data points to avoid over-aggregation or data loss.
    """
    try:
        start_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00"))
        window_seconds = (end_dt - start_dt).total_seconds()
        target_step_seconds = max(60, window_seconds / 100)  # At least 60s, up to 100 points
        
        if target_step_seconds >= 3600:
            return f"{int(target_step_seconds / 3600)}h"
        elif target_step_seconds >= 60:
            return f"{int(target_step_seconds / 60)}m"
        else:
            return "30s"  # minimum step
    except Exception:
        return "30s"  # fallback


def detect_metric_range_anomalies(
    service_name: str,
    namespace: str,
    start_time: str,
    end_time: str,
    step: str = "30s",
    incident_time: str = "",
    component_type: str = "",
) -> list[dict]:
    events: list[dict] = []

    queries = _build_queries(service_name, namespace,
                             start_time=start_time, end_time=end_time)

    # FIX #3: Remove component type-based skipping. Instead, use whatever queries
    # the profile returned. If profile has no latency_query, it's already filtered out.
    # This allows components with latency metrics (e.g., workers calling HTTP) to
    # still be detected.
    # OLD CODE REMOVED:
    # _NON_API_TYPES = {"worker", "worker_compute", "outbox", "batch", "cron", "consumer"}
    # if component_type in _NON_API_TYPES:
    #     queries.pop("latency_p95", None)
    #     queries.pop("error_rate", None)

    # FIX #2: Calculate optimal step based on time window instead of using fixed "30s"
    # This prevents over-aggregation (too coarse) or data loss (too fine)
    calculated_step = _calculate_optimal_step(start_time, end_time)
    if step == "30s":  # Use calculated step only if user didn't override
        step = calculated_step
    
    logger.info(f"[METRIC RANGE ANOMALY] {service_name}: window step={step}, component_type={component_type}")

    # Parallel metric queries — all metrics for this service fetched concurrently
    from concurrent.futures import ThreadPoolExecutor, as_completed
    range_data: dict[str, list[tuple[float, float]]] = {}

    with ThreadPoolExecutor(max_workers=min(len(queries), 5)) as pool:
        futures = {
            pool.submit(
                query_prometheus_range,
                query=promql,
                start_time=start_time,
                end_time=end_time,
                step=step,
                service=service_name,
                namespace=namespace,
                incident_time=incident_time,
            ): metric_name
            for metric_name, promql in queries.items()
        }
        for future in as_completed(futures):
            metric_name = futures[future]
            try:
                result = future.result()
                if result.get("status") == "success":
                    range_data[metric_name] = _extract_series_values(result)
            except Exception:
                continue

    mem_mult  = get_range_threshold("memory_spike_multiplier", 1.5)
    mem_min   = get_range_threshold("memory_min_mb",           500)
    cpu_mult  = get_range_threshold("cpu_spike_multiplier",    2.0)
    cpu_min   = get_range_threshold("cpu_min_millicores",      200)
    rst_delta = get_range_threshold("restart_delta_min",       1)

    # Classify each metric key into a signal category via LLM
    # so we handle whatever keys the profile returned without hardcoding them
    signal_map = _classify_range_keys(list(range_data.keys()), service_name)

    for key, pts in range_data.items():
        if not pts:
            continue
        category = signal_map.get(key, "unknown")

        if category == "memory":
            baseline = max(1.0, _median([v for _, v in pts]))
            for ts, value in pts:
                if value >= baseline * mem_mult and value >= mem_min:
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type="memory_spike", severity="ERROR",
                        value=value, threshold=baseline * mem_mult,
                        message=f"Memory spike: {value:.0f}Mi (baseline {baseline:.0f}Mi)",
                    ))
                    break

        elif category == "cpu":
            baseline = max(10.0, _median([v for _, v in pts]))
            for ts, value in pts:
                if value >= baseline * cpu_mult and value >= cpu_min:
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type="cpu_spike", severity="ERROR",
                        value=value, threshold=baseline * cpu_mult,
                        message=f"CPU spike: {value:.0f}m (baseline {baseline:.0f}m)",
                    ))
                    break

        elif category == "restarts":
            previous: float | None = None
            for ts, value in pts:
                if previous is not None and value - previous >= rst_delta:
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type="restart_spike", severity="ERROR",
                        value=value - previous, threshold=rst_delta,
                        message=f"Restart spike: {int(value - previous)} new restart(s)",
                    ))
                    break
                previous = value

        elif category == "latency":
            # FIX #3: No component type check — if profile has latency, use it
            # Workers with HTTP dependencies can still have latency anomalies
            lat_spike = get_service_threshold(service_name, "latency_spike_ms", 3000)
            lat_warn  = get_service_threshold(service_name, "latency_warning_ms", 1000)
            for ts, value in pts:
                value_ms = value * 1000  # profile stores seconds
                if value_ms >= lat_spike:
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type="latency_spike", severity="ERROR",
                        value=value_ms, threshold=lat_spike,
                        message=f"Latency spike: {value_ms:.0f}ms",
                    ))
                    break
                elif value_ms >= lat_warn:
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type="latency_warning", severity="WARNING",
                        value=value_ms, threshold=lat_warn,
                        message=f"Latency elevated: {value_ms:.0f}ms",
                    ))
                    break

        elif category in ("error", "error_rate"):
            # FIX #3: No component type check — if profile has error metrics, use them
            err_spike = get_metric_threshold("error_rate_spike_per_min", 50)
            err_warn  = get_metric_threshold("error_rate_warning_per_min", 10)
            for ts, value in pts:
                rps = value * 60
                if rps >= err_spike:
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type="error_rate_spike", severity="ERROR",
                        value=rps, threshold=err_spike,
                        message=f"Error rate spike: {rps:.0f}/min",
                    ))
                    break
                elif rps >= err_warn:
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type="error_rate_warning", severity="WARNING",
                        value=rps, threshold=err_warn,
                        message=f"Error rate elevated: {rps:.0f}/min",
                    ))
                    break

        elif category == "consumer_active":
            # Drop to zero = consumer died
            values = [v for _, v in pts]
            if values and max(values) > 0 and values[-1] == 0:
                ts = pts[-1][0]
                events.append(metric_to_incident_event(
                    service=service_name,
                    timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                    signal_type="consumer_death", severity="ERROR",
                    value=0, threshold=1,
                    message=f"Consumer active count dropped to 0 ({key})",
                ))

        elif category in ("consumer_errors", "consumer_retries"):
            baseline = max(0.01, _median([v for _, v in pts]))
            err_mult = get_range_threshold("consumer_error_multiplier", 3.0)
            for ts, value in pts:
                if value >= baseline * err_mult:
                    signal = "consumer_error" if category == "consumer_errors" else "retry"
                    events.append(metric_to_incident_event(
                        service=service_name,
                        timestamp=_iso(datetime.fromtimestamp(ts, tz=timezone.utc)),
                        signal_type=signal, severity="ERROR",
                        value=value, threshold=baseline * err_mult,
                        message=f"{key} spike: {value:.3f}/s (baseline {baseline:.3f}/s)",
                    ))
                    break

    # FIX #3: Always run percentile analysis if the service has latency metrics
    # Percentile anomaly detection will gracefully handle services without latency data
    events.extend(detect_latency_percentile_anomalies(
        service_name=service_name,
        namespace=namespace,
        start_time=start_time,
        end_time=end_time,
        step=step,
        incident_time=incident_time,
    ))

    return events


def _first_series_values(result: dict) -> list:
    if result.get("status") != "success":
        return []
    series = result.get("data", {}).get("result", [])
    if not series:
        return []
    return series[0].get("values", [])


def build_latency_quantile_query(service_name: str, namespace: str, quantile: float) -> str:
    return (
        f'histogram_quantile({quantile}, '
        f'sum by (le) (rate(http_request_duration_seconds_bucket'
        f'{{app_kubernetes_io_name="{service_name}", kubernetes_namespace="{namespace}"}}[5m])))'
    )


def fetch_latency_percentile_ranges(
    service_name: str,
    namespace: str,
    start_time: str,
    end_time: str,
    step: str = "30s",
    incident_time: str = "",
) -> dict:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    quantiles = get_latency_percentile_config("quantiles", {"p50": 0.50, "p95": 0.95, "p99": 0.99})
    output = {}

    with ThreadPoolExecutor(max_workers=len(quantiles)) as pool:
        futures = {
            pool.submit(
                query_prometheus_range,
                query=build_latency_quantile_query(service_name, namespace, quantile),
                start_time=start_time,
                end_time=end_time,
                step=step,
                service=service_name,
                namespace=namespace,
                incident_time=incident_time,
            ): name
            for name, quantile in quantiles.items()
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                output[name] = _first_series_values(future.result())
            except Exception:
                output[name] = []
    return output


def detect_latency_percentile_anomalies(
    service_name: str,
    namespace: str,
    start_time: str,
    end_time: str,
    step: str = "30s",
    incident_time: str = "",
) -> list[dict]:
    events: list[dict] = []
    ranges = fetch_latency_percentile_ranges(service_name, namespace, start_time, end_time, step, incident_time)

    p50_values = ranges.get("p50", [])
    p95_values = ranges.get("p95", [])
    p99_values = ranges.get("p99", [])

    if not p95_values and not p99_values:
        return []

    by_ts: dict = {}
    for ts, value in p50_values:
        by_ts.setdefault(ts, {})["p50"] = float(value) * 1000
    for ts, value in p95_values:
        by_ts.setdefault(ts, {})["p95"] = float(value) * 1000
    for ts, value in p99_values:
        by_ts.setdefault(ts, {})["p99"] = float(value) * 1000

    tail_p50_max = get_latency_percentile_config("tail_p50_max_ms", 300)
    tail_p95_min = get_latency_percentile_config("tail_p95_min_ms", 1500)
    tail_p99_min = get_latency_percentile_config("tail_p99_min_ms", 3000)
    p99_spike    = get_latency_percentile_config("p99_spike_ms",    5000)
    p95_warning  = get_latency_percentile_config("p95_warning_ms",  1000)

    for ts in sorted(by_ts.keys(), key=lambda x: float(x)):
        item = by_ts[ts]
        p50 = item.get("p50")
        p95 = item.get("p95")
        p99 = item.get("p99")
        timestamp = _iso(datetime.fromtimestamp(float(ts), tz=timezone.utc))

        if p50 is not None and p95 is not None and p99 is not None and p50 < tail_p50_max and p95 >= tail_p95_min and p99 >= tail_p99_min:
            events.append(metric_to_incident_event(
                service=service_name, timestamp=timestamp,
                signal_type="tail_latency_degradation", severity="ERROR",
                value=p99, threshold=3000,
                message=f"Tail latency degradation: p50={p50:.0f}ms p95={p95:.0f}ms p99={p99:.0f}ms",
            ))
            break

        if p99 is not None and p99 >= p99_spike:
            events.append(metric_to_incident_event(
                service=service_name, timestamp=timestamp,
                signal_type="latency_spike", severity="ERROR",
                value=p99, threshold=5000,
                message=f"P99 latency spike: p99={p99:.0f}ms",
            ))
            break

        if p95 is not None and p95 >= p95_warning:
            events.append(metric_to_incident_event(
                service=service_name, timestamp=timestamp,
                signal_type="latency_warning", severity="WARNING",
                value=p95, threshold=1000,
                message=f"P95 latency elevated: p95={p95:.0f}ms",
            ))
            break

    return events


def fetch_metric_range_events_for_services(
    services: list[str],
    namespace: str,
    start_time: str,
    end_time: str,
    step: str = "30s",
    incident_time: str = "",
) -> list[dict]:
    """Parallel per-service metric range anomaly detection."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    all_events: list[dict] = []
    if not services:
        return all_events

    with ThreadPoolExecutor(max_workers=min(len(services), 4)) as pool:
        futures = {
            pool.submit(
                detect_metric_range_anomalies,
                service_name=svc,
                namespace=namespace,
                start_time=start_time,
                end_time=end_time,
                step=step,
                incident_time=incident_time,
            ): svc
            for svc in services
        }
        for future in as_completed(futures):
            try:
                all_events.extend(future.result())
            except Exception:
                continue
    return all_events
