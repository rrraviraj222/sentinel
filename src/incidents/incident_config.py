from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "incident_config.json"
_REGISTRY_PATH = Path(__file__).resolve().parents[2] / "data" / "service_registry.json"


@lru_cache(maxsize=1)
def _load() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


@lru_cache(maxsize=64)
def _load_service(service: str) -> dict:
    """Load service thresholds from the service registry. Returns {} if not found."""
    try:
        if not _REGISTRY_PATH.exists():
            return {}
        registry = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
        for ns_name, ns_data in registry.items():
            if not isinstance(ns_data, dict) or "services" not in ns_data:
                continue
            services = ns_data.get("services", {})
            if service in services:
                return services[service].get("thresholds", {})
        return {}
    except Exception:
        return {}


def reload() -> None:
    """Force reload from disk — call after editing any config file at runtime."""
    global ROOT_CAUSE_SIGNALS, SYMPTOM_SIGNALS
    _load.cache_clear()
    _load_service.cache_clear()
    ROOT_CAUSE_SIGNALS = get_root_cause_signals()
    SYMPTOM_SIGNALS = get_symptom_signals()


# ── Metric thresholds ─────────────────────────────────────────────────────────

def get_metric_threshold(key: str, default: float) -> float:
    return float(_load().get("metric_thresholds", {}).get(key, default))


def get_range_threshold(key: str, default: float) -> float:
    return float(_load().get("range_thresholds", {}).get(key, default))


# ── T0 detection ─────────────────────────────────────────────────────────────

def get_t0_config(key: str, default: float) -> float:
    return float(_load().get("t0_detection", {}).get(key, default))


# ── Adaptive window ───────────────────────────────────────────────────────────

def get_expansion_steps() -> list[int]:
    return _load().get("adaptive_window", {}).get("expansion_steps_minutes", [2, 5, 15, 30])


def get_confidence_threshold() -> float:
    return float(_load().get("adaptive_window", {}).get("confidence_threshold", 0.70))


# ── Signal weights ────────────────────────────────────────────────────────────

# Default signal weights when incident_config.json is not present.
# These cover all known failure signals across infrastructure and application layers.
_DEFAULT_SIGNAL_WEIGHTS: dict[str, float] = {
    # Root-cause signals (high weight = strong root indicator)
    "oom":                  1.00,
    "oomkilled":            1.00,
    "crash":                0.95,
    "resource_exhaustion":  0.95,
    "restart":              0.92,
    "state_corruption":     0.90,
    "data_corruption":      0.90,
    "deployment":           0.85,
    "config":               0.85,
    "connection_refused":   0.82,
    "consumer_death":       0.80,
    "dependency":           0.75,
    "backpressure":         0.70,
    # Propagation signals (medium weight = may be root or symptom)
    "kafka_lag":            0.65,
    "retry_storm":          0.60,
    "timeout":              0.55,
    "circuit_breaker":      0.50,
    # Symptom signals (low weight = usually downstream effect)
    "latency":              0.40,
    "error_rate":           0.35,
    "trace":                0.30,
    "error_log":            0.20,
    "http_5xx":             0.20,
    "unknown":              0.10,
}

# Signal priority: lower number = stronger root-cause candidate.
# Used by T0 detection to pick the most significant signal.
_DEFAULT_SIGNAL_PRIORITY: dict[str, int] = {
    "oom":                  1,
    "oomkilled":            1,
    "crash":                1,
    "resource_exhaustion":  2,
    "restart":              2,
    "state_corruption":     3,
    "data_corruption":      3,
    "deployment":           3,
    "config":               4,
    "connection_refused":   4,
    "consumer_death":       5,
    "dependency":           5,
    "backpressure":         6,
    "kafka_lag":            6,
    "retry_storm":          6,
    "timeout":              7,
    "circuit_breaker":      7,
    "latency":              8,
    "error_rate":           8,
    "trace":                8,
    "error_log":            9,
    "http_5xx":             9,
    "unknown":              99,
}

# Signals that are ALWAYS root-cause indicators (used for confidence boosting)
_DEFAULT_ROOT_CAUSE_SIGNALS: set[str] = {
    "oom", "oomkilled", "crash", "resource_exhaustion", "restart",
    "state_corruption", "data_corruption", "deployment", "config",
    "connection_refused", "consumer_death", "dependency",
}

# Signals that are ALWAYS symptoms (downstream effects, never pivot to these)
_DEFAULT_SYMPTOM_SIGNALS: set[str] = {
    "error_log", "latency", "trace", "http_5xx", "error_rate", "unknown", "",
}


def _get_signal_roles() -> dict[str, str]:
    """Load custom signal role assignments from config."""
    return _load().get("signal_roles", {})


def get_root_cause_signals() -> set[str]:
    """Get the full set of root-cause signals (defaults + user-defined)."""
    custom_roles = _get_signal_roles()
    extra_root = {sig for sig, role in custom_roles.items() if role == "root_cause"}
    # Remove any signals that user reclassified away from root_cause
    removed = {sig for sig, role in custom_roles.items() if role != "root_cause" and sig in _DEFAULT_ROOT_CAUSE_SIGNALS}
    return (_DEFAULT_ROOT_CAUSE_SIGNALS | extra_root) - removed


def get_symptom_signals() -> set[str]:
    """Get the full set of symptom signals (defaults + user-defined)."""
    custom_roles = _get_signal_roles()
    extra_symptom = {sig for sig, role in custom_roles.items() if role == "symptom"}
    removed = {sig for sig, role in custom_roles.items() if role != "symptom" and sig in _DEFAULT_SYMPTOM_SIGNALS}
    return (_DEFAULT_SYMPTOM_SIGNALS | extra_symptom) - removed


# Dynamic properties — always read from config for freshness
ROOT_CAUSE_SIGNALS = get_root_cause_signals()
SYMPTOM_SIGNALS = get_symptom_signals()


def get_signal_weights() -> dict[str, float]:
    loaded = _load().get("signal_weights", {})
    # Merge: config file overrides defaults, but defaults provide full coverage
    merged = dict(_DEFAULT_SIGNAL_WEIGHTS)
    merged.update(loaded)
    return merged


def get_signal_weight(signal: str, default: float = 0.10) -> float:
    loaded = _load().get("signal_weights", {})
    if signal in loaded:
        return float(loaded[signal])
    return float(_DEFAULT_SIGNAL_WEIGHTS.get(signal, default))


def get_signal_priority() -> dict[str, int]:
    loaded = {k: int(v) for k, v in _load().get("signal_priority", {}).items() if not k.startswith("_")}
    merged = dict(_DEFAULT_SIGNAL_PRIORITY)
    merged.update(loaded)
    return merged


# ── Source weights ────────────────────────────────────────────────────────────

def get_source_weights() -> dict[str, float]:
    return dict(_load().get("source_weights", {}))


def get_source_weight(source: str, default: float = 0.70) -> float:
    return float(_load().get("source_weights", {}).get(source, default))


# ── Fusion bonuses ────────────────────────────────────────────────────────────

def get_fusion_config(key: str, default: float) -> float:
    return float(_load().get("fusion", {}).get(key, default))


# ── Boost overrides ───────────────────────────────────────────────────────────

def get_boost_overrides() -> dict[str, float]:
    return dict(_load().get("boost_overrides", {}))


# ── Latency percentiles ─────────────────────────────────────────────────────

def get_latency_percentile_config(key: str, default) -> any:
    return _load().get("latency_percentiles", {}).get(key, default)


# ── Per-service overrides ─────────────────────────────────────────────────────

def get_service_threshold(service: str, key: str, default: float) -> float:
    """3-level fallback:
    1. config/service_thresholds/<service>.json
    2. incident_config.json  metric_thresholds
    3. hardcoded default passed in the call
    """
    svc = _load_service(service)
    if key in svc and not key.startswith("_"):
        return float(svc[key])
    return get_metric_threshold(key, default)
