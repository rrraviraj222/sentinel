"""
Registry Build Node
=====================
Serves cached registry immediately. Never blocks investigation.
Triggers background enrichment only when cache is stale.

TTLs:
  registry:       6h  — rebuild from cluster
  metric_profile: 24h — re-discover GMP metrics
"""

import threading
import time
from datetime import datetime, timezone

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()

REGISTRY_TTL_HOURS = 6
METRIC_PROFILE_TTL_HOURS = 24
# Background re-enrichment TTL is longer — no point re-probing GMP every 24h
# during normal operation. Only re-enrich if profile is missing or very old.
BACKGROUND_ENRICH_TTL_HOURS = 72
# Max stale services to enrich per request — prevents quota bursts
_MAX_BACKGROUND_ENRICH = 3

# Track in-flight enrichment per namespace to avoid duplicate threads
_enrichment_in_progress: set[str] = set()
_enrichment_lock = threading.Lock()


@safe_node("registry_build", fallback={})
def registry_build_node(state: IncidentState) -> dict:
    namespace = state.get("resolved_namespace", "")
    if not namespace:
        return {}

    # Skip registry build for guidance/how-to queries that don't need live infra
    if not state.get("requires_live_service", True):
        logger.info(f"[REGISTRY BUILD] skipped — requires_live_service=False")
        return {}

    try:
        from src.pipeline.service_registry import _all_rows, _load, build_registry

        rows = _all_rows(namespace)

        if rows:
            registry = _load()
            meta = registry.get(namespace, {}).get("_meta", {})
            built_at = meta.get("built_at", "")
            age_hours = _age_hours(built_at)

            if age_hours < REGISTRY_TTL_HOURS:
                logger.info(f"[REGISTRY CACHE HIT] {namespace}: {len(rows)} services, age={age_hours:.1f}h")
            else:
                logger.info(f"[REGISTRY CACHE STALE] {namespace}: age={age_hours:.1f}h > {REGISTRY_TTL_HOURS}h — refreshing in background")
                _rebuild_background(namespace)

            # Only enrich services that actually need it — never enrich the whole
            # namespace just because one service triggered a request
            requested_service = (
                state.get("canonical_service_name")
                or (state.get("parsed_input") or {}).get("service_name", "")
            )
            stale_services = _find_stale_services(rows, requested_service)
            if stale_services:
                logger.info(f"[REGISTRY ENRICH] {len(stale_services)} services need metric enrichment: {stale_services[:5]}")
                _enrich_background(namespace, stale_services)
            else:
                logger.info(f"[REGISTRY ENRICH] all metric profiles fresh — skipping background enrichment")
            return {}

        # Cache miss — build synchronously (first time only)
        logger.info(f"[REGISTRY CACHE MISS] {namespace}: empty — building from cluster")
        result = build_registry(namespace, force=True)
        services = result.get("services", {})
        logger.info(f"[REGISTRY BUILD] {namespace}: built {len(services)} services")
        _enrich_background(namespace, list(services.keys()))

    except Exception as e:
        logger.warning(f"[REGISTRY BUILD] Failed: {e}")

    return {}


def _enrich_background(namespace: str, services: list[str] | None = None) -> None:
    """Fire-and-forget metric profile enrichment for specific services only.
    Uses a per-service lock so concurrent requests for different services
    don't silently drop each other.
    """
    if not services:
        return

    # Only skip services already being enriched, not the whole namespace
    with _enrichment_lock:
        pending = [s for s in services if f"{namespace}:{s}" not in _enrichment_in_progress]
        for s in pending:
            _enrichment_in_progress.add(f"{namespace}:{s}")

    if not pending:
        logger.info(f"[BACKGROUND ENRICHMENT] all services already in-progress, skipping")
        return

    def _run():
        try:
            logger.info(f"[BACKGROUND ENRICHMENT STARTED] namespace={namespace} services={pending}")
            from src.pipeline.service_registry import enrich_observability
            count = enrich_observability(namespace, service_filter=pending)
            logger.info(f"[BACKGROUND ENRICHMENT COMPLETED] namespace={namespace} enriched={count}")
        except Exception as e:
            logger.debug(f"[BACKGROUND ENRICHMENT COMPLETED] namespace={namespace} error={e}")
        finally:
            with _enrichment_lock:
                for s in pending:
                    _enrichment_in_progress.discard(f"{namespace}:{s}")

    threading.Thread(target=_run, daemon=True).start()


def _find_stale_services(rows: dict, requested_service: str) -> list[str]:
    """
    Return only services that genuinely need metric enrichment.
    - Requested service is excluded — if it was just used successfully by the
      foreground query, its profile works regardless of discovered_at age.
    - Other services: only those with missing or incomplete profiles (no cpu/memory).
      Age-based re-enrichment is left to setup_fresh.py, not triggered per-request.
    """
    stale: list[str] = []

    for canonical, row in rows.items():
        if canonical == requested_service:
            # Never re-enrich the requested service during a live query.
            # The foreground query just proved the profile works.
            continue
        if len(stale) >= _MAX_BACKGROUND_ENRICH:
            break
        # Only enrich services with missing or incomplete profiles
        if _service_profile_missing(row):
            stale.append(canonical)

    return stale


def _service_profile_missing(row: dict) -> bool:
    """Return True only if the metric profile is absent or missing core metrics.
    Does NOT check age — age-based refresh is for setup_fresh.py only.
    """
    profile = row.get("observability", {}).get("metric_profile", {})
    if not profile:
        return True
    return not (profile.get("cpu_metric") and profile.get("memory_metric"))


def _rebuild_background(namespace: str) -> None:
    """Rebuild stale registry in background."""
    def _run():
        try:
            from src.pipeline.service_registry import build_registry
            build_registry(namespace, force=True)
            logger.info(f"[REGISTRY BUILD] background rebuild complete: {namespace}")
        except Exception as e:
            logger.debug(f"[REGISTRY BUILD] background rebuild failed: {e}")

    threading.Thread(target=_run, daemon=True).start()


def _age_hours(iso_str: str) -> float:
    if not iso_str:
        return float("inf")
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    except Exception:
        return float("inf")
