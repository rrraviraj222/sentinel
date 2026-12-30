"""
Alias Validator
================
Validates expanded service aliases against the service registry BEFORE
any GMP/GCP/K8s query is issued.

Fix #1: Blind alias expansion generates aliases that don't exist.
This module prunes them to only confirmed registry entries.

Validation checks (in order):
  1. Exact canonical match in registry
  2. K8s deployment exists (via registry k8s_and_prometheus field)
  3. GCP name match (via registry gcp[] list)
  4. Metric profile exists (observability.metric_profile.source == gmp_validated)

Expected impact: removes 60–80% of useless telemetry queries.
"""

from __future__ import annotations

from src.common.logger import get_logger

logger = get_logger()


def validate_aliases_against_registry(
    aliases: list[str],
    namespace: str,
    registry: dict | None = None,
) -> list[str]:
    """
    Filter aliases to only those confirmed to exist in the registry.

    Args:
        aliases: expanded alias list from expand_service_aliases()
        namespace: K8s namespace
        registry: pre-loaded registry dict (services section). If None, loads from disk.

    Returns:
        Validated alias list. Falls back to original list if registry is empty
        (avoids breaking investigations when registry is stale/missing).
    """
    services = _get_services(namespace, registry)
    if not services:
        logger.warning(
            f"[alias_validator] registry empty for namespace={namespace} — "
            "skipping validation, using all aliases"
        )
        return aliases

    validated: list[str] = []
    rejected: list[str] = []

    for alias in aliases:
        if _alias_exists(alias, services):
            validated.append(alias)
        else:
            rejected.append(alias)

    if rejected:
        logger.info(
            f"[alias_validator] pruned={rejected} "
            f"validated={validated} namespace={namespace}"
        )

    # Safety: if everything was pruned (registry mismatch), return originals
    if not validated:
        logger.warning(
            f"[alias_validator] all aliases pruned — registry may be stale. "
            f"Falling back to original aliases={aliases[:3]}"
        )
        return aliases

    return validated


def _get_services(namespace: str, registry: dict | None) -> dict:
    """Load services dict from registry or disk."""
    if registry is not None:
        # Caller passed pre-loaded services dict directly
        if "services" in registry:
            return registry["services"]
        # Or passed the full registry file structure
        return registry.get(namespace, {}).get("services", {})

    try:
        from src.pipeline.service_registry import _load
        data = _load()
        return data.get(namespace, {}).get("services", {})
    except Exception as e:
        logger.warning(f"[alias_validator] registry load failed: {e}")
        return {}


def _alias_exists(alias: str, services: dict) -> bool:
    """
    Check if alias maps to a real service in the registry.
    Checks: canonical, k8s_and_prometheus, gcp list, metric_profile existence.
    """
    alias_lower = alias.lower()

    for canonical, row in services.items():
        # 1. Canonical name match
        if canonical.lower() == alias_lower:
            return True

        # 2. K8s deployment name match
        k8s = (row.get("k8s_and_prometheus") or "").lower()
        if k8s == alias_lower:
            return True

        # 3. GCP name match
        if any(g.lower() == alias_lower for g in row.get("gcp", [])):
            return True

        # 4. Metric profile validated — alias is a pod prefix pattern
        profile = row.get("observability", {}).get("metric_profile", {})
        if profile.get("source") == "gmp_validated":
            label_profiles = profile.get("label_profiles", {})
            for lp in label_profiles.values():
                pattern = (lp.get("match_pattern") or "").lower().rstrip(".*")
                if pattern and alias_lower.startswith(pattern):
                    return True

    return False


# ── Fatal signal early termination ────────────────────────────────────────────

# Signals that indicate high-confidence root cause — stop expanding investigation
FATAL_SIGNALS = frozenset({
    "oom", "oomkilled", "out of memory", "outofmemoryexception",
    "consumer disconnected", "consumer closed", "consumer thread died",
    "connection loss from rabbitmq", "consumer connection lost",
    "fatal exception", "unhandled exception", "process crashed",
    "panic", "signal 9", "crashloopbackoff",
    "pod restart detected", "restart spike",
})


def should_terminate_early(evidence: dict) -> tuple[bool, str]:
    """
    Check if HIGH-CONFIDENCE fatal evidence has been found.
    If so, return (True, reason) to stop investigation expansion.

    Fix #4: Early termination on fatal signals.
    """
    # Check GCP error logs
    error_logs = str(evidence.get("error_logs", "")).lower()
    # Check K8s signals
    oom_signals = evidence.get("oom_signals", [])
    restarts = evidence.get("restarts", [])
    previous_logs = str(evidence.get("previous_logs", "")).lower()

    combined = error_logs + " " + previous_logs

    for signal in FATAL_SIGNALS:
        if signal in combined:
            reason = f"fatal_signal_detected: {signal}"
            logger.info(f"[alias_validator] early_termination reason={reason}")
            return True, reason

    if oom_signals:
        return True, f"oom_signal: {oom_signals[0]}"

    # High restart count is also terminal
    if restarts and len(restarts) >= 3:
        return True, f"restart_storm: count={len(restarts)}"

    return False, ""


# ── Progressive window expansion ──────────────────────────────────────────────

_WINDOW_STEPS_MINUTES = [15, 30, 60, 120]


def next_window_minutes(current_minutes: int, has_evidence: bool, confidence: float) -> int | None:
    """
    Fix #5: Progressive window expansion.
    Returns next window size in minutes, or None if no expansion needed.

    Only expand if:
    - no evidence found, OR
    - conflicting evidence, OR
    - confidence below threshold
    """
    if has_evidence and confidence >= 0.70:
        return None  # sufficient evidence — do not expand

    for step in _WINDOW_STEPS_MINUTES:
        if step > current_minutes:
            logger.info(
                f"[alias_validator] window_expand "
                f"current={current_minutes}m → next={step}m "
                f"has_evidence={has_evidence} confidence={confidence:.2f}"
            )
            return step

    return None  # already at max window
