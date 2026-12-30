from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote

import requests

from src.core.config import PROMETHEUS_URL as _CONFIG_PROMETHEUS_URL, DEFAULT_NAMESPACE as _CONFIG_NAMESPACE
from src.incidents.incident_config import get_range_threshold

_SVC_DIR = Path(__file__).resolve().parents[2] / "config" / "service_thresholds"
_SVC_DIR.mkdir(parents=True, exist_ok=True)

_PROMETHEUS_URL = _CONFIG_PROMETHEUS_URL


def _baseline_days()  -> int:   return int(get_range_threshold("baseline_days",  7))
def _memory_buffer()  -> float: return get_range_threshold("memory_buffer",  0.05)
def _cpu_buffer()     -> float: return get_range_threshold("cpu_buffer",     1.20)
def _latency_buffer() -> float: return get_range_threshold("latency_buffer", 2.0)
def _restart_buffer() -> int:   return int(get_range_threshold("restart_buffer", 2))


# =========================================================
# PROMETHEUS HELPERS
# =========================================================

def _prom_query(promql: str) -> float | None:
    """Run an instant PromQL query, return the first scalar value or None."""
    try:
        url = f"{_PROMETHEUS_URL}/api/v1/query?query={quote(promql)}"
        resp = requests.get(url, timeout=15)
        if resp.status_code != 200:
            return None
        data = resp.json().get("data", {}).get("result", [])
        if not data:
            return None
        return float(data[0]["value"][1])
    except Exception:
        return None


def _prom_range_query(promql: str, start: str, end: str, step: str = "5m") -> list[float]:
    """Run a range PromQL query, return all values as a list of floats."""
    try:
        url = (
            f"{_PROMETHEUS_URL}/api/v1/query_range"
            f"?query={quote(promql)}"
            f"&start={quote(start)}&end={quote(end)}&step={step}"
        )
        resp = requests.get(url, timeout=5)
        if resp.status_code != 200:
            return []
        series = resp.json().get("data", {}).get("result", [])
        if not series:
            return []
        return [float(v[1]) for v in series[0].get("values", []) if v[1] not in ("NaN", "Inf", "-Inf")]
    except Exception:
        return []


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    idx = int(len(s) * p / 100)
    return s[min(idx, len(s) - 1)]


# =========================================================
# BASELINE CALCULATION
# =========================================================

def calculate_service_baselines(
    service_name: str,
    namespace: str = "",
    days: int = 0,
) -> dict:
    """
    Query GMP for p95 baselines using whatever validated queries exist in the
    service's metric profile. No hardcoded metric categories.
    Returns {} if GMP unreachable or no queries available.
    """
    ns   = namespace or _CONFIG_NAMESPACE
    days = days or _baseline_days()
    now  = datetime.now(timezone.utc)
    start = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end   = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    baselines: dict = {
        "service": service_name, "namespace": ns,
        "days": days, "calculated_at": now.isoformat()
    }

    # Load validated queries from registry — whatever categories exist
    profile = {}
    try:
        from src.pipeline.service_registry import _all_rows
        rows = _all_rows(ns)
        profile = rows.get(service_name, {}).get("observability", {}).get("metric_profile", {})
    except Exception:
        pass

    # Collect all _query fields from profile dynamically
    metric_queries = {
        k.replace("_query", ""): v
        for k, v in profile.items()
        if k.endswith("_query") and v
        and not k.startswith("request_")  # request_query duplicates error_query
    }

    # If profile has no queries, fall back to generic K8s infrastructure queries
    if not metric_queries:
        metric_queries = {
            "cpu":      f'sum(rate(container_cpu_usage_seconds_total{{kubernetes_namespace="{ns}",pod=~"{service_name}.*"}}[5m])) * 1000',
            "memory":   f'sum(container_memory_working_set_bytes{{kubernetes_namespace="{ns}",pod=~"{service_name}.*"}}) / 1048576',
            "restarts": f'sum(kube_pod_container_status_restarts_total{{kubernetes_namespace="{ns}",pod=~"{service_name}.*"}})',
        }

    def _gmp_range(query: str) -> list[float]:
        try:
            from src.core.rate_limiter import query_gmp_safe
            from src.core.config import GCP_PROJECTS
            project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
            if not project:
                return []
            result = query_gmp_safe(project, query, start, end, "5m", background=True)
            series = result.get("data", {}).get("result", [])
            if not series:
                return []
            return [float(v[1]) for v in series[0].get("values", [])
                    if v[1] not in ("NaN", "Inf", "-Inf")]
        except Exception:
            return []

    # Query GMP for every metric category that exists
    for category, query in metric_queries.items():
        values = _gmp_range(query)
        if not values:
            continue
        p95 = _percentile(values, 95)
        if p95 is None:
            continue
        baselines[f"{category}_p95"] = round(p95, 3)
        baselines[f"{category}_max"] = round(max(values), 3)
        baselines[f"{category}_min"] = round(min(values), 3)

    # Also get resource limits/requests for ratio calculation
    for resource, unit, divisor in [("memory", "mb", 1048576), ("cpu", "m", 0.001)]:
        limit_q = f'sum(kube_pod_container_resource_limits{{kubernetes_namespace="{ns}",pod=~"{service_name}.*",resource="{resource}"}}){" / " + str(divisor) if divisor != 1 else ""}'
        limit_vals = _gmp_range(limit_q)
        if limit_vals:
            baselines[f"{resource}_limit_{unit}"] = round(max(limit_vals), 1)

    return baselines


# =========================================================
# THRESHOLD CALCULATION
# =========================================================

def calculate_thresholds(baselines: dict) -> dict:
    """
    Convert raw baselines into spike/warning thresholds.
    Uses LLM to determine appropriate thresholds for whatever metrics exist.
    No hardcoded assumptions about which metrics a service has.
    """
    if not baselines or "service" not in baselines:
        return {}

    # Extract just the numeric baseline values (exclude metadata keys)
    metric_baselines = {
        k: v for k, v in baselines.items()
        if k not in ("service", "namespace", "days", "calculated_at")
        and isinstance(v, (int, float))
    }

    if not metric_baselines:
        return {}

    try:
        from langchain_core.prompts import ChatPromptTemplate
        from pydantic import BaseModel, Field
        from src.core.llm import get_chat_llm

        class MetricThreshold(BaseModel):
            metric: str = Field(description="metric name from baselines")
            spike_key: str = Field(description="threshold key name for spike, e.g. cpu_spike_ratio")
            spike_value: float = Field(description="spike threshold value")
            warning_key: str = Field(description="threshold key name for warning")
            warning_value: float = Field(description="warning threshold value")
            why: str = Field(description="one sentence explaining the threshold")

        class ThresholdSet(BaseModel):
            thresholds: list[MetricThreshold]

        prompt = ChatPromptTemplate.from_messages([
            ("system", """You are an SRE threshold calculator. Given observed p95 baseline values for a service, calculate appropriate spike and warning thresholds.

Rules:
- spike threshold: the value that indicates a serious problem requiring immediate attention (typically 2-5x baseline for rates, 85-95% of limit for resource ratios)
- warning threshold: the value that indicates the service is under stress but not yet critical (typically 1.5-2x baseline)
- For ratio metrics (0-1 range): use ratio values
- For absolute metrics (millicores, MB, ms): use absolute values with appropriate buffer
- For count metrics (restarts): use integer counts
- Name keys descriptively: {metric}_spike_ratio, {metric}_spike_ms, {metric}_spike_count etc.

Service: {service}
Baseline window: {days} days"""),
            ("human", "Calculate thresholds for these baseline values:\n{baselines}"),
        ])

        llm = get_chat_llm().with_structured_output(ThresholdSet)
        result: ThresholdSet = (prompt | llm).invoke({
            "service": baselines.get("service", ""),
            "days": baselines.get("days", 7),
            "baselines": "\n".join(f"{k}: {v}" for k, v in metric_baselines.items()),
        })

        thresholds = {}
        why = {}
        for t in result.thresholds:
            thresholds[t.spike_key]   = t.spike_value
            thresholds[t.warning_key] = t.warning_value
            why[t.spike_key]   = t.why
            why[t.warning_key] = t.why

        return {"thresholds": thresholds, "why": why}

    except Exception as e:
        # LLM unavailable — apply simple 2x/1.5x multipliers to whatever p95 values exist
        import logging
        logging.getLogger(__name__).warning(f"[threshold_calc] LLM failed: {e} — using simple multipliers")
        thresholds = {}
        why = {}

        # Get resource limits for clamping (prevent thresholds exceeding physical limits)
        memory_limit = metric_baselines.get("memory_limit_mb", 0)
        cpu_limit = metric_baselines.get("cpu_limit_m", 0)

        for k, v in metric_baselines.items():
            if "_p95" in k:
                base_name = k.replace("_p95", "")
                spike_val = round(v * 2.0, 3)
                warning_val = round(v * 1.5, 3)

                # Clamp memory thresholds to 95% of limit (OOM kills at limit)
                if "memory" in base_name and memory_limit > 0:
                    limit_95 = round(memory_limit * 0.95, 3)
                    if spike_val > limit_95:
                        spike_val = limit_95
                        why_note = f"clamped to 95% of limit ({memory_limit} MB) — OOM kills at limit"
                    else:
                        why_note = f"2x p95 baseline ({v})"
                    warning_val = min(warning_val, round(memory_limit * 0.80, 3))
                    thresholds[f"{base_name}_spike"] = spike_val
                    thresholds[f"{base_name}_warning"] = warning_val
                    why[f"{base_name}_spike"] = why_note
                    why[f"{base_name}_warning"] = f"1.5x p95 or 80% of limit"
                # Clamp CPU thresholds to 95% of limit
                elif "cpu" in base_name and cpu_limit > 0:
                    limit_95 = round(cpu_limit * 0.95, 3)
                    if spike_val > limit_95:
                        spike_val = limit_95
                    warning_val = min(warning_val, round(cpu_limit * 0.80, 3))
                    thresholds[f"{base_name}_spike"] = spike_val
                    thresholds[f"{base_name}_warning"] = warning_val
                    why[f"{base_name}_spike"] = f"2x p95 baseline ({v}), clamped to 95% of limit"
                    why[f"{base_name}_warning"] = f"1.5x p95 baseline ({v})"
                else:
                    thresholds[f"{base_name}_spike"] = spike_val
                    thresholds[f"{base_name}_warning"] = warning_val
                    why[f"{base_name}_spike"] = f"2x p95 baseline ({v})"
                    why[f"{base_name}_warning"] = f"1.5x p95 baseline ({v})"

        return {"thresholds": thresholds, "why": why}


# =========================================================
# WRITE SERVICE FILE
# =========================================================

def write_service_threshold_file(
    service_name: str,
    thresholds: dict,
    why: dict,
    baselines: dict,
    overwrite: bool = False,
) -> Path:
    """Write config/service_thresholds/<service>.json. Returns the path written."""
    path = _SVC_DIR / f"{service_name}.json"
    if path.exists() and not overwrite:
        return path

    data = {
        "_service":        service_name,
        "_comment":        (
            f"Auto-calculated from {baselines.get('days', 7)}-day Prometheus baseline "
            f"on {baselines.get('calculated_at', 'unknown')[:10]}. "
            f"Edit values below if they don't match your service's behaviour."
        ),
        "_baselines": {
            k: v for k, v in baselines.items()
            if k not in ("service", "namespace", "days", "calculated_at")
        },
        "_why": why,
        **thresholds,
    }

    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


# =========================================================
# MAIN ENTRY POINT
# =========================================================

def ensure_service_thresholds(
    service_name: str,
    namespace: str = "",
    overwrite: bool = False,
) -> dict:
    """
    Called automatically before any investigation.
    Saves thresholds to service registry (single source of truth).
    """
    # Check registry — if thresholds already exist, skip
    try:
        import json as _json
        from pathlib import Path as _Path
        reg_path = _Path(__file__).resolve().parents[2] / "data" / "service_registry.json"
        if reg_path.exists() and not overwrite:
            reg = _json.loads(reg_path.read_text(encoding="utf-8"))
            for ns_name, ns_data in reg.items():
                if not isinstance(ns_data, dict) or "services" not in ns_data:
                    continue
                services = ns_data.get("services", {})
                if service_name in services and services[service_name].get("thresholds"):
                    return {}  # Already has thresholds
    except Exception:
        pass

    ns = namespace or _CONFIG_NAMESPACE
    baselines = calculate_service_baselines(service_name, namespace=ns)
    if not baselines or len(baselines) <= 4:
        return {}

    result = calculate_thresholds(baselines)
    if not result or not result.get("thresholds"):
        return {}

    # Write to service registry (single source of truth)
    _save_thresholds_to_registry(service_name, namespace, baselines, result["thresholds"])

    # clear lru_cache so the new data is picked up immediately
    from src.incidents.incident_config import reload
    reload()

    return result["thresholds"]


def _save_thresholds_to_registry(
    service_name: str,
    namespace: str,
    baselines: dict,
    thresholds: dict,
) -> None:
    """Save thresholds and baselines to the service registry."""
    try:
        import json as _json
        from pathlib import Path as _Path
        reg_path = _Path(__file__).resolve().parents[2] / "data" / "service_registry.json"
        if not reg_path.exists():
            return

        reg = _json.loads(reg_path.read_text(encoding="utf-8"))
        ns = namespace or _CONFIG_NAMESPACE

        # Find the service in registry
        for ns_name, ns_data in reg.items():
            if not isinstance(ns_data, dict) or "services" not in ns_data:
                continue
            services = ns_data.get("services", {})
            if service_name in services:
                services[service_name]["baselines"] = {
                    k: v for k, v in baselines.items()
                    if k not in ("service", "namespace", "days", "calculated_at")
                    and isinstance(v, (int, float))
                }
                services[service_name]["thresholds"] = thresholds
                services[service_name]["_threshold_source"] = f"auto-calculated {baselines.get('calculated_at', '')[:10]}"
                reg_path.write_text(_json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")
                return
    except Exception:
        pass
