"""
Observability Router
======================
Routes metrics queries based on incident age vs telemetry retention windows.

States:
  LIVE_OBSERVABILITY         — within Prometheus retention
  HISTORICAL_OBSERVABILITY   — beyond Prometheus, within Cloud Monitoring retention
  DEGRADED_OBSERVABILITY     — partial data expected
  EXPIRED_OBSERVABILITY      — beyond all retention, skip metrics entirely
"""

from __future__ import annotations

import os
import time
import threading
from datetime import datetime, timezone
from typing import Callable

from src.common.logger import get_logger

logger = get_logger()

# ── Per-investigation deduplication cache ─────────────────────────────────────
# Prevents the same query from being executed multiple times in one investigation.
# Thread-safe. Call reset_query_cache() at investigation start.

_query_cache: dict[str, dict] = {}
_cache_lock = threading.Lock()
_cm_empty_count = 0  # track consecutive Cloud Monitoring empties
_CM_EMPTY_THRESHOLD = 3  # skip CM after this many consecutive empties
_retention_logged = False  # log retention decision only once


def reset_query_cache():
    """Call at the start of each investigation to clear stale cache."""
    global _query_cache, _cm_empty_count, _retention_logged
    with _cache_lock:
        _query_cache = {}
        _cm_empty_count = 0
        _retention_logged = False

# ── Retention config ──────────────────────────────────────────────────────────
# Configurable via env vars or src.core.config

def _cfg_int(env_key: str, config_attr: str, default: int) -> int:
    try:
        val = os.getenv(env_key)
        if val:
            return int(val)
    except Exception:
        pass
    try:
        import importlib
        cfg = importlib.import_module("src.core.config")
        return int(getattr(cfg, config_attr, default))
    except Exception:
        return default


PROMETHEUS_RETENTION_DAYS    = _cfg_int("PROMETHEUS_RETENTION_DAYS",    "PROMETHEUS_RETENTION_DAYS",    1)
CLOUD_MONITORING_RETENTION_DAYS = _cfg_int("CLOUD_MONITORING_RETENTION_DAYS", "CLOUD_MONITORING_RETENTION_DAYS", 42)  # 6 weeks

PROMETHEUS_RETENTION_HOURS      = PROMETHEUS_RETENTION_DAYS * 24
CLOUD_MONITORING_RETENTION_HOURS = CLOUD_MONITORING_RETENTION_DAYS * 24


# ── Observability states ──────────────────────────────────────────────────────

LIVE_OBSERVABILITY       = "LIVE_OBSERVABILITY"
HISTORICAL_OBSERVABILITY = "HISTORICAL_OBSERVABILITY"
DEGRADED_OBSERVABILITY   = "DEGRADED_OBSERVABILITY"
EXPIRED_OBSERVABILITY    = "EXPIRED_OBSERVABILITY"


def calculate_incident_age_hours(incident_time: str) -> float:
    """Return how many hours ago the incident occurred. 0.0 if unknown."""
    if not incident_time:
        return 0.0
    try:
        ts = incident_time.strip().replace("Z", "+00:00")
        incident_dt = datetime.fromisoformat(ts)
        if incident_dt.tzinfo is None:
            incident_dt = incident_dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - incident_dt
        return max(0.0, delta.total_seconds() / 3600)
    except Exception:
        return 0.0


def get_observability_state(incident_time: str = "") -> tuple[str, float]:
    """Return (state, age_hours)."""
    age_hours = calculate_incident_age_hours(incident_time)

    if age_hours <= PROMETHEUS_RETENTION_HOURS:
        return LIVE_OBSERVABILITY, age_hours
    if age_hours <= CLOUD_MONITORING_RETENTION_HOURS:
        return HISTORICAL_OBSERVABILITY, age_hours
    return EXPIRED_OBSERVABILITY, age_hours


def get_source_priority(incident_time: str = "") -> list[str]:
    """Return ordered list of metric sources to try. Empty list = skip metrics."""
    state, age_hours = get_observability_state(incident_time)

    logger.info(
        f"[OBS ROUTER] incident_age_hours={age_hours:.1f} "
        f"prom_retention={PROMETHEUS_RETENTION_HOURS}h "
        f"cm_retention={CLOUD_MONITORING_RETENTION_HOURS}h "
        f"state={state}"
    )

    if state == LIVE_OBSERVABILITY:
        logger.info("[OBS ROUTER] Using live metrics path: gmp -> prometheus -> cloud_monitoring")
        return ["gmp", "prometheus", "cloud_monitoring"]

    if state == HISTORICAL_OBSERVABILITY:
        logger.info(f"[OBS ROUTER] Using historical metrics path: gmp -> cloud_monitoring")
        logger.info(f"[OBS ROUTER] Skipping Prometheus due to retention policy (age={age_hours:.1f}h > {PROMETHEUS_RETENTION_HOURS}h)")
        return ["gmp", "cloud_monitoring"]

    # EXPIRED
    logger.info(
        f"[OBSERVABILITY EXPIRED] incident_age={age_hours:.0f}h exceeds all retention "
        f"(cloud_monitoring={CLOUD_MONITORING_RETENTION_HOURS}h) — skipping metrics"
    )
    return []


def get_expiry_explanation(incident_time: str = "") -> str:
    """Return human-readable explanation when metrics are unavailable."""
    state, age_hours = get_observability_state(incident_time)
    age_days = age_hours / 24

    if state == EXPIRED_OBSERVABILITY:
        return (
            f"Metrics unavailable: telemetry retention expired. "
            f"Incident is {age_days:.0f} days old — "
            f"Prometheus retains {PROMETHEUS_RETENTION_DAYS}d, "
            f"Cloud Monitoring retains {CLOUD_MONITORING_RETENTION_DAYS}d."
        )
    if state == HISTORICAL_OBSERVABILITY:
        return (
            f"Using Cloud Monitoring historical data only. "
            f"Prometheus data expired ({age_days:.0f}d > {PROMETHEUS_RETENTION_DAYS}d retention)."
        )
    return ""


class TimedResult:
    def __init__(self):
        self.prometheus_ms: float = 0.0
        self.gmp_ms: float = 0.0
        self.cloud_monitoring_ms: float = 0.0
        self.result: dict = {}
        self.metrics_source_used: str = "unavailable"
        self.observability_state: str = LIVE_OBSERVABILITY

    def to_dict(self) -> dict:
        return {
            **self.result,
            "metrics_source_used": self.metrics_source_used,
            "observability_state": self.observability_state,
            "source_timing_ms": {
                "prometheus": round(self.prometheus_ms, 1),
                "gmp": round(self.gmp_ms, 1),
                "cloud_monitoring": round(self.cloud_monitoring_ms, 1),
            },
        }


def route_metrics_query(
    incident_time: str,
    prometheus_fn: Callable[[], dict],
    gmp_fn: Callable[[], dict],
    cloud_monitoring_fn: Callable[[], dict],
    cache_key: str = "",
) -> dict:
    """
    Execute metrics query against sources in priority order.
    Skips all sources if incident is beyond retention window.
    Uses per-investigation cache to avoid duplicate queries.
    """
    global _cm_empty_count, _retention_logged

    # ── Deduplication: return cached result if same query already ran ──
    if cache_key:
        with _cache_lock:
            if cache_key in _query_cache:
                return _query_cache[cache_key]

    state, age_hours = get_observability_state(incident_time)
    priority = _get_source_priority_quiet(state, age_hours)
    timed = TimedResult()
    timed.observability_state = state

    # Expired — skip all API calls
    if not priority:
        explanation = get_expiry_explanation(incident_time)
        result = {
            "status": "skipped",
            "source": "unavailable",
            "data": {"result": []},
            "warning": explanation,
            "metrics_source_used": "unavailable",
            "observability_state": EXPIRED_OBSERVABILITY,
            "source_timing_ms": {"prometheus": 0, "gmp": 0, "cloud_monitoring": 0},
        }
        if cache_key:
            with _cache_lock:
                _query_cache[cache_key] = result
        return result

    source_fns = {
        "prometheus": prometheus_fn,
        "gmp": gmp_fn,
        "cloud_monitoring": cloud_monitoring_fn,
    }

    last_result = {
        "status": "error", "source": "unavailable",
        "data": {"result": []}, "error": "all_sources_failed",
    }

    for source in priority:
        # Skip Cloud Monitoring if it has consistently returned empty
        if source == "cloud_monitoring":
            with _cache_lock:
                if _cm_empty_count >= _CM_EMPTY_THRESHOLD:
                    logger.debug(f"[OBS ROUTER] skipping cloud_monitoring (empty_count={_cm_empty_count})")
                    continue

        fn = source_fns.get(source)
        if not fn:
            continue

        t0 = time.monotonic()
        try:
            result = fn()
        except Exception as e:
            result = {"status": "error", "source": source, "data": {"result": []}, "error": str(e)}
        elapsed_ms = (time.monotonic() - t0) * 1000

        if source == "prometheus":
            timed.prometheus_ms = elapsed_ms
        elif source == "gmp":
            timed.gmp_ms = elapsed_ms
        elif source == "cloud_monitoring":
            timed.cloud_monitoring_ms = elapsed_ms

        last_result = result

        if result.get("status") == "success" and result.get("data", {}).get("result"):
            timed.result = result
            timed.metrics_source_used = source
            logger.info(f"[OBS ROUTER] source={source} returned data in {elapsed_ms:.0f}ms")
            # Reset CM empty count on success
            if source == "cloud_monitoring":
                with _cache_lock:
                    _cm_empty_count = 0
            final = timed.to_dict()
            if cache_key:
                with _cache_lock:
                    _query_cache[cache_key] = final
            return final

        # Track Cloud Monitoring empties
        if source == "cloud_monitoring":
            with _cache_lock:
                _cm_empty_count += 1
            logger.info(f"[OBS ROUTER] source=cloud_monitoring empty in {elapsed_ms:.0f}ms (empty_count={_cm_empty_count})")
        else:
            logger.debug(f"[OBS ROUTER] source={source} empty/error in {elapsed_ms:.0f}ms, trying next")

    timed.result = last_result
    timed.metrics_source_used = "unavailable"
    final = timed.to_dict()
    if cache_key:
        with _cache_lock:
            _query_cache[cache_key] = final
    return final


def _get_source_priority_quiet(state: str, age_hours: float) -> list[str]:
    """Return source priority without excessive logging (logs once per investigation)."""
    global _retention_logged

    if state == LIVE_OBSERVABILITY:
        if not _retention_logged:
            logger.info("[OBS ROUTER] Using live metrics path: gmp -> prometheus -> cloud_monitoring")
            _retention_logged = True
        return ["gmp", "prometheus", "cloud_monitoring"]

    if state == HISTORICAL_OBSERVABILITY:
        if not _retention_logged:
            logger.info(
                f"[OBS ROUTER] incident_age={age_hours:.1f}h — HISTORICAL mode. "
                f"Skipping Prometheus (>{PROMETHEUS_RETENTION_HOURS}h). Using: gmp -> cloud_monitoring"
            )
            _retention_logged = True
        return ["gmp", "cloud_monitoring"]

    # EXPIRED
    if not _retention_logged:
        logger.info(
            f"[OBS ROUTER] incident_age={age_hours:.0f}h — EXPIRED. "
            f"Beyond all retention (cm={CLOUD_MONITORING_RETENTION_HOURS}h). Skipping metrics."
        )
        _retention_logged = True
    return []
