"""
Adaptive Baseline Manager
========================
Provides robust baseline retrieval with multiple fallback strategies.
- Method 1: Service profile (pre-configured)
- Method 2: Same time yesterday (seasonal patterns)
- Method 3: Historical window (last 5 minutes)
- Method 4: Hardcoded defaults (final fallback)

All methods return consistent structure:
{
    'mean': float,
    'std': float,
    'median': float,
    'p95': float,
    'count': int,
    'source': str,
}
"""

from datetime import datetime, timedelta, timezone
from typing import Any
import numpy as np


def _parse_ts(ts: str) -> datetime:
    """Parse ISO timestamp to datetime."""
    if ts.endswith("Z"):
        ts = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def get_baseline_from_service_profile(
    service_profile: dict | None,
    signal_type: str,
) -> dict | None:
    """
    Method 1: Extract baseline from pre-configured service profile.
    
    Returns None if not available or stale.
    """
    if not service_profile:
        return None
    
    try:
        baseline = service_profile.get("baseline", {}).get(signal_type)
        if not baseline:
            return None
        
        # Check if baseline is recent (within 24 hours)
        updated = service_profile.get("last_updated")
        if updated:
            updated_dt = _parse_ts(updated)
            age_hours = (datetime.now(timezone.utc) - updated_dt).total_seconds() / 3600
            if age_hours > 24:
                return None  # Stale, try other methods
        
        return {
            "mean": baseline.get("p50", 0),
            "std": baseline.get("std", baseline.get("p50", 0) * 0.2),
            "median": baseline.get("p50", 0),
            "p95": baseline.get("p95", 0),
            "count": 100,
            "source": "service_profile",
        }
    except Exception:
        return None


def get_baseline_from_events(
    events: list,
    service: str,
    metric_name: str,
    window_minutes: int = 5,
) -> dict | None:
    """
    Method 3: Compute baseline from historical events.
    
    Filters events by service and time window, extracts metric values.
    Returns None if insufficient data.
    """
    if not events:
        return None
    
    try:
        current_time = datetime.now(timezone.utc)
        cutoff_time = current_time - timedelta(minutes=window_minutes)
        
        # Extract metric values from events
        values = []
        for event in events:
            try:
                event_time = _parse_ts(event.get("timestamp", ""))
                event_service = event.get("service", "")
                
                if (event_service == service and 
                    cutoff_time <= event_time <= current_time):
                    
                    # Try to extract metric value
                    value = None
                    if metric_name in event:
                        value = float(event[metric_name])
                    elif "metadata" in event and metric_name in event["metadata"]:
                        value = float(event["metadata"][metric_name])
                    
                    if value is not None:
                        values.append(value)
            except (ValueError, TypeError, KeyError):
                continue
        
        if len(values) < 3:
            return None
        
        return {
            "mean": float(np.mean(values)),
            "std": float(np.std(values)) if len(values) > 1 else 0,
            "median": float(np.median(values)),
            "p95": float(np.percentile(values, 95)),
            "count": len(values),
            "source": "historical_events",
        }
    except Exception:
        return None


def get_baseline_from_buckets(
    bucket_counts: list[int],
    lookback_buckets: int = 30,
    bucket_timestamps: list[str] | None = None,
    current_hour: int | None = None,
) -> dict:
    """
    Method 3b: Compute baseline from event count buckets (YOUR CURRENT METHOD).
    
    Enhanced with time-of-day seasonality awareness:
    - If bucket_timestamps are provided, only uses buckets from similar time-of-day
    - This prevents 9 AM traffic spikes from triggering false positives at 3 AM
    
    Args:
        bucket_counts: Event counts per bucket
        lookback_buckets: How many buckets to consider
        bucket_timestamps: Optional ISO timestamps for each bucket
        current_hour: Current hour (0-23) for seasonality filtering
    """
    if len(bucket_counts) < 5:
        # Not enough history, use defaults
        return {
            "mean": 2.0,
            "std": 1.0,
            "median": 2.0,
            "p95": 5.0,
            "count": len(bucket_counts),
            "source": "bucket_defaults",
        }
    
    # Use last N buckets as baseline
    baseline_buckets = bucket_counts[-lookback_buckets:]
    
    # Seasonality adjustment: filter to same time-of-day window (±2 hours)
    if bucket_timestamps and current_hour is not None and len(bucket_timestamps) == len(bucket_counts):
        try:
            seasonal_values = []
            for i, ts in enumerate(bucket_timestamps[-lookback_buckets:]):
                bucket_hour = _parse_ts(ts).hour
                # Include buckets within ±2 hours of current time
                hour_diff = abs(bucket_hour - current_hour)
                if hour_diff > 12:
                    hour_diff = 24 - hour_diff  # Handle wraparound (23 vs 1)
                if hour_diff <= 2:
                    idx = len(bucket_counts) - lookback_buckets + i
                    if 0 <= idx < len(bucket_counts):
                        seasonal_values.append(bucket_counts[idx])
            
            # Use seasonal values only if we have enough data points
            if len(seasonal_values) >= 5:
                baseline_buckets = seasonal_values
        except Exception:
            pass  # Fall through to non-seasonal baseline
    
    return {
        "mean": float(np.mean(baseline_buckets)),
        "std": max(float(np.std(baseline_buckets)), 0.5) if len(baseline_buckets) > 1 else 1.0,
        "median": float(np.median(baseline_buckets)),
        "p95": float(np.percentile(baseline_buckets, 95)),
        "count": len(baseline_buckets),
        "source": "historical_buckets_seasonal" if (bucket_timestamps and current_hour is not None) else "historical_buckets",
    }


def get_baseline_adaptive(
    service: str,
    signal_type: str,
    current_value: float | None = None,
    service_profile: dict | None = None,
    events: list | None = None,
    bucket_counts: list[int] | None = None,
    metric_name: str = "value",
) -> dict:
    """
    Adaptive baseline retrieval with priority fallback.
    
    Priority order:
    1. Service profile (pre-configured)
    2. Historical events (last 5 minutes)
    3. Bucket counts (your existing method)
    4. Hardcoded defaults
    """
    
    # Priority 1: Service profile
    baseline = get_baseline_from_service_profile(service_profile, signal_type)
    if baseline:
        return baseline
    
    # Priority 2: Historical events
    if events:
        baseline = get_baseline_from_events(events, service, metric_name)
        if baseline:
            return baseline
    
    # Priority 3: Bucket counts (YOUR EXISTING METHOD - backward compatible)
    if bucket_counts:
        return get_baseline_from_buckets(bucket_counts)
    
    # Priority 4: Hardcoded defaults
    return {
        "mean": 50.0,
        "std": 10.0,
        "median": 50.0,
        "p95": 80.0,
        "count": 0,
        "source": "hardcoded_default",
    }


def calculate_z_score(value: float, baseline: dict) -> float:
    """
    Calculate Z-score: how many standard deviations away from mean?
    
    Z = (X - mean) / std
    """
    mean = baseline.get("mean", 50)
    std = baseline.get("std", 10)
    
    if std == 0:
        return 0.0
    
    return (value - mean) / std


def calculate_mad_score(value: float, baseline: dict) -> float:
    """
    Calculate Modified Z-score using Median Absolute Deviation.
    
    More robust than Z-score for skewed distributions.
    Modified-Z = 0.6745 * (X - median) / MAD
    """
    median = baseline.get("median", baseline.get("mean", 50))
    
    # MAD is approximated as std for compatibility
    # In production, store actual MAD in baseline
    mad = baseline.get("std", 10) * 0.7
    
    if mad == 0:
        return 0.0
    
    return 0.6745 * (value - median) / mad


def is_anomaly_simple(
    value: float,
    baseline: dict,
    threshold_z: float = 3.0,
    threshold_mad: float = 3.5,
) -> tuple[bool, float, str]:
    """
    Simple anomaly detection using Z-score or MAD.
    
    Returns: (is_anomaly, score, reason)
    """
    z_score = calculate_z_score(value, baseline)
    mad_score = calculate_mad_score(value, baseline)
    
    is_anomaly = False
    reason = ""
    score = 0.0
    
    if z_score > threshold_z:
        is_anomaly = True
        score = min(1.0, z_score / (threshold_z * 2))
        reason = f"Z-score={z_score:.2f} > {threshold_z}"
    elif mad_score > threshold_mad:
        is_anomaly = True
        score = min(1.0, mad_score / (threshold_mad * 2))
        reason = f"MAD-score={mad_score:.2f} > {threshold_mad}"
    
    return is_anomaly, score, reason


# =========================================================
# PERSISTENT BASELINE STORE
# =========================================================
# Provides "yesterday's normal" for a service by reading from:
# 1. Service registry baselines (data/service_registry.json)
# 2. GMP historical query (same time window yesterday / last week)
# 3. Local cache file (artifacts/baselines/<service>.json)
#
# This eliminates the gap where only in-session buckets were used,
# giving the detector a real "normal" to compare against even when
# an incident starts with a burst from the very first event.
# =========================================================

from pathlib import Path
import json as _json

_BASELINE_CACHE_DIR = Path(__file__).resolve().parents[2] / "artifacts" / "baselines"


def get_persistent_baseline(
    service: str,
    signal_type: str = "event_rate",
    current_hour: int | None = None,
) -> dict | None:
    """
    Get a persistent baseline for a service from stored data.
    
    Priority:
    1. Service registry baselines (data/service_registry.json)
    2. Cached baseline from artifacts/baselines/<service>.json
    3. GMP query for same time-of-day yesterday (if available)
    
    Returns baseline dict or None if no persistent data available.
    """
    # Priority 1: Service threshold file (pre-computed from 7-day Prometheus data)
    baseline = _load_from_threshold_file(service, signal_type)
    if baseline:
        return baseline
    
    # Priority 2: Cached baseline file
    baseline = _load_from_cache(service, signal_type, current_hour)
    if baseline:
        return baseline
    
    # Priority 3: Live GMP query for yesterday's same hour (async-safe, may fail)
    baseline = _query_gmp_baseline(service, signal_type, current_hour)
    if baseline:
        # Cache it for future use
        _save_to_cache(service, signal_type, current_hour, baseline)
        return baseline
    
    return None


def _load_from_threshold_file(service: str, signal_type: str) -> dict | None:
    """
    Load baseline from the service registry (single source of truth).
    
    Maps signal_type to the appropriate metric:
      oom/memory_spike → memory baselines
      cpu_spike → cpu baselines
      restart_spike → restarts baselines
      latency_spike → latency baselines
      event_rate → uses restarts as proxy for event frequency
    """
    baselines = _load_baselines_from_registry(service)
    
    if not baselines:
        return None
    
    # Map signal_type to metric category
    signal_to_metric = {
        "oom": "memory",
        "memory_spike": "memory",
        "memory_warning": "memory",
        "cpu_spike": "cpu",
        "cpu_warning": "cpu",
        "restart_spike": "restarts",
        "pod_restart": "restarts",
        "latency_spike": "latency",
        "latency_warning": "latency",
        "latency": "latency",
        "error_rate_spike": "error_rate",
        "event_rate": "restarts",  # proxy
    }
    
    metric_key = signal_to_metric.get(signal_type, "")
    
    p95_key = f"{metric_key}_p95"
    max_key = f"{metric_key}_max"
    min_key = f"{metric_key}_min"
    
    if p95_key in baselines:
        p95 = float(baselines[p95_key])
        max_val = float(baselines.get(max_key, p95 * 1.5))
        min_val = float(baselines.get(min_key, p95 * 0.3))
        
        # Estimate mean using weighted average: mean ≈ 0.4×p95 + 0.6×min
        # This accounts for right-skewed ops distributions where most values
        # are near the lower end, with p95 representing the upper tail.
        # Better than (p95+min)/2 which overestimates for skewed data.
        mean = 0.4 * p95 + 0.6 * min_val
        
        # Estimate std from IQR approximation: std ≈ (p95 - min) / 3.5
        # For normal-ish distributions, range/4 works; for right-skewed ops
        # data, /3.5 is more conservative (tighter std = more sensitive detection)
        std = (p95 - min_val) / 3.5
        
        return {
            "mean": mean,
            "std": max(std, 0.5),
            "median": mean,
            "p95": p95,
            "max": max_val,
            "min": min_val,
            "count": 2016,
            "source": f"service_registry/{service}",
            "signal_type": signal_type,
            "metric_category": metric_key,
        }
    
    # Fallback: use any available baseline data
    any_p95 = next(
        (v for k, v in baselines.items() if k.endswith("_p95") and isinstance(v, (int, float))),
        None
    )
    if any_p95 is not None:
        return {
            "mean": float(any_p95) * 0.6,
            "std": float(any_p95) * 0.25,
            "median": float(any_p95) * 0.6,
            "p95": float(any_p95),
            "count": 2016,
            "source": f"service_registry/{service}_generic",
            "signal_type": signal_type,
        }
    
    return None


def _load_baselines_from_registry(service: str) -> dict | None:
    """
    Load baselines from the service registry (data/service_registry.json).
    This is the single source of truth — users edit via Service Config UI.
    """
    try:
        registry_path = Path(__file__).resolve().parents[2] / "data" / "service_registry.json"
        if not registry_path.exists():
            return None
        
        registry = _json.loads(registry_path.read_text(encoding="utf-8"))
        
        # Search all namespaces for the service
        for ns_name, ns_data in registry.items():
            if not isinstance(ns_data, dict) or "services" not in ns_data:
                continue
            services = ns_data.get("services", {})
            if service in services:
                svc_data = services[service]
                baselines = svc_data.get("baselines", {})
                if baselines:
                    return baselines
        
        return None
    except Exception:
        return None


def _load_from_cache(service: str, signal_type: str, current_hour: int | None) -> dict | None:
    """Load cached baseline from artifacts/baselines/<service>.json."""
    cache_path = _BASELINE_CACHE_DIR / f"{service}.json"
    if not cache_path.exists():
        return None
    
    try:
        data = _json.loads(cache_path.read_text(encoding="utf-8"))
        
        # Check staleness (cache valid for 24 hours)
        cached_at = data.get("_cached_at", "")
        if cached_at:
            cached_dt = _parse_ts(cached_at)
            age_hours = (datetime.now(timezone.utc) - cached_dt).total_seconds() / 3600
            if age_hours > 24:
                return None  # Stale cache
        
        # Look for time-of-day specific baseline
        if current_hour is not None:
            hourly_key = f"hour_{current_hour:02d}"
            if hourly_key in data:
                hourly = data[hourly_key]
                return {
                    "mean": float(hourly.get("mean", 0)),
                    "std": max(float(hourly.get("std", 1)), 0.5),
                    "median": float(hourly.get("median", 0)),
                    "p95": float(hourly.get("p95", 0)),
                    "count": int(hourly.get("count", 0)),
                    "source": f"cached_baseline/{service}/hour_{current_hour}",
                    "signal_type": signal_type,
                }
        
        # Fallback to aggregate baseline
        if "aggregate" in data:
            agg = data["aggregate"]
            return {
                "mean": float(agg.get("mean", 0)),
                "std": max(float(agg.get("std", 1)), 0.5),
                "median": float(agg.get("median", 0)),
                "p95": float(agg.get("p95", 0)),
                "count": int(agg.get("count", 0)),
                "source": f"cached_baseline/{service}/aggregate",
                "signal_type": signal_type,
            }
        
        return None
    except Exception:
        return None


def _query_gmp_baseline(service: str, signal_type: str, current_hour: int | None) -> dict | None:
    """
    Query GMP for yesterday's metrics at the same time-of-day.
    
    This gives us "what was normal for this service 24h ago at this hour?"
    Falls back gracefully if GMP is unavailable.
    """
    try:
        from src.core.rate_limiter import query_gmp_safe
        from src.core.config import GCP_PROJECTS, DEFAULT_NAMESPACE
        
        project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        namespace = DEFAULT_NAMESPACE or ""
        if not project or not namespace:
            return None
        
        # Query a 2-hour window centered on the same hour yesterday
        now = datetime.now(timezone.utc)
        yesterday = now - timedelta(days=1)
        
        if current_hour is not None:
            # Center the window on the same hour yesterday
            window_start = yesterday.replace(hour=max(0, current_hour - 1), minute=0, second=0)
            window_end = yesterday.replace(hour=min(23, current_hour + 1), minute=59, second=59)
        else:
            # Use same time yesterday ±1 hour
            window_start = yesterday - timedelta(hours=1)
            window_end = yesterday + timedelta(hours=1)
        
        start_iso = window_start.strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = window_end.strftime("%Y-%m-%dT%H:%M:%SZ")
        
        # Map signal_type to a PromQL query
        signal_to_query = {
            "event_rate": f'sum(rate(container_cpu_usage_seconds_total{{kubernetes_namespace="{namespace}",pod=~"{service}.*"}}[5m])) * 1000',
            "cpu_spike": f'sum(rate(container_cpu_usage_seconds_total{{kubernetes_namespace="{namespace}",pod=~"{service}.*"}}[5m])) * 1000',
            "memory_spike": f'sum(container_memory_working_set_bytes{{kubernetes_namespace="{namespace}",pod=~"{service}.*"}}) / 1048576',
            "oom": f'sum(container_memory_working_set_bytes{{kubernetes_namespace="{namespace}",pod=~"{service}.*"}}) / 1048576',
            "restart_spike": f'sum(kube_pod_container_status_restarts_total{{kubernetes_namespace="{namespace}",pod=~"{service}.*"}})',
            "latency_spike": f'histogram_quantile(0.95, sum(rate(http_server_request_duration_seconds_bucket{{kubernetes_namespace="{namespace}",pod=~"{service}.*"}}[5m])) by (le))',
        }
        
        query = signal_to_query.get(signal_type, signal_to_query["event_rate"])
        
        result = query_gmp_safe(project, query, start_iso, end_iso, "5m", background=True)
        
        if result.get("status") in ("error", "degraded"):
            return None
        
        series = result.get("data", {}).get("result", [])
        if not series:
            return None
        
        values = [
            float(v[1]) for v in series[0].get("values", [])
            if v[1] not in ("NaN", "Inf", "-Inf")
        ]
        
        if len(values) < 3:
            return None
        
        return {
            "mean": float(np.mean(values)),
            "std": max(float(np.std(values)), 0.5),
            "median": float(np.median(values)),
            "p95": float(np.percentile(values, 95)),
            "count": len(values),
            "source": f"gmp_yesterday/{service}",
            "signal_type": signal_type,
            "query_window": f"{start_iso} to {end_iso}",
        }
    except Exception:
        return None


def _save_to_cache(
    service: str,
    signal_type: str,
    current_hour: int | None,
    baseline: dict,
) -> None:
    """Save baseline to local cache for future use."""
    try:
        _BASELINE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path = _BASELINE_CACHE_DIR / f"{service}.json"
        
        # Load existing cache or create new
        if cache_path.exists():
            data = _json.loads(cache_path.read_text(encoding="utf-8"))
        else:
            data = {}
        
        data["_cached_at"] = datetime.now(timezone.utc).isoformat()
        data["_service"] = service
        
        # Store hourly baseline
        if current_hour is not None:
            hourly_key = f"hour_{current_hour:02d}"
            data[hourly_key] = {
                "mean": baseline.get("mean", 0),
                "std": baseline.get("std", 1),
                "median": baseline.get("median", 0),
                "p95": baseline.get("p95", 0),
                "count": baseline.get("count", 0),
                "signal_type": signal_type,
            }
        
        # Update aggregate (running average across all hours)
        if "aggregate" not in data:
            data["aggregate"] = baseline.copy()
        else:
            # Weighted merge: keep 80% old, 20% new
            agg = data["aggregate"]
            for key in ("mean", "std", "median", "p95"):
                if key in baseline and key in agg:
                    agg[key] = 0.8 * float(agg[key]) + 0.2 * float(baseline[key])
            agg["count"] = int(agg.get("count", 0)) + baseline.get("count", 0)
            data["aggregate"] = agg
        
        cache_path.write_text(_json.dumps(data, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass  # Cache write failure is non-critical


def get_baseline_with_persistence(
    service: str,
    signal_type: str,
    bucket_counts: list[int] | None = None,
    bucket_timestamps: list[str] | None = None,
    current_hour: int | None = None,
) -> dict:
    """
    Top-level baseline retrieval that combines persistent data with session data.
    
    Priority:
    1. Persistent baseline (service thresholds / GMP yesterday / cache)
    2. Session bucket counts with seasonality (current session data)
    3. Hardcoded defaults
    
    When both persistent and session data are available, blends them:
    - Uses persistent baseline mean/std as the reference
    - Adjusts if session data shows a significantly different pattern
      (the service may have legitimately changed behavior)
    """
    persistent = get_persistent_baseline(service, signal_type, current_hour)
    
    session_baseline = None
    if bucket_counts and len(bucket_counts) >= 5:
        session_baseline = get_baseline_from_buckets(
            bucket_counts,
            lookback_buckets=30,
            bucket_timestamps=bucket_timestamps,
            current_hour=current_hour,
        )
    
    # Case 1: Persistent available — use it (best data quality)
    if persistent:
        # If session data also exists, sanity-check for regime change
        if session_baseline and session_baseline.get("mean", 0) > 0:
            session_mean = session_baseline["mean"]
            persistent_mean = persistent["mean"]
            
            # If session mean is 5x+ different from persistent, the service
            # behavior has changed (new deployment, traffic pattern shift)
            # — trust session data more in that case
            if persistent_mean > 0 and session_mean / persistent_mean > 5:
                # Blend: 30% persistent, 70% session (regime change detected)
                return {
                    "mean": 0.3 * persistent_mean + 0.7 * session_mean,
                    "std": max(0.3 * persistent.get("std", 1) + 0.7 * session_baseline.get("std", 1), 0.5),
                    "median": 0.3 * persistent.get("median", 0) + 0.7 * session_baseline.get("median", 0),
                    "p95": max(persistent.get("p95", 0), session_baseline.get("p95", 0)),
                    "count": persistent.get("count", 0) + session_baseline.get("count", 0),
                    "source": f"blended_regime_change/{persistent.get('source', 'persistent')}",
                }
        
        return persistent
    
    # Case 2: Only session data available
    if session_baseline:
        return session_baseline
    
    # Case 3: No data at all
    return {
        "mean": 2.0,
        "std": 1.0,
        "median": 2.0,
        "p95": 5.0,
        "count": 0,
        "source": "hardcoded_default",
    }
