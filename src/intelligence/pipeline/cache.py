"""TTL cache for GitLab pipeline API responses.

Pipeline metadata is immutable once a pipeline finishes.
Cache pipeline info and job lists for 24h to avoid GitLab rate limits.
"""

import time
from typing import Any, Optional

from src.common.logger import get_logger
from src.core.config import PIPELINE_CACHE_TTL_HOURS

logger = get_logger()

# In-memory TTL cache
_cache: dict[str, tuple[float, Any]] = {}

# TTL in seconds (from config, default 24 hours)
_DEFAULT_TTL = PIPELINE_CACHE_TTL_HOURS * 3600


def _cache_key(category: str, project: str, resource_id: int | str) -> str:
    """Build a unique cache key."""
    return f"{category}:{project}:{resource_id}"


def get_cached(category: str, project: str, resource_id: int | str) -> Optional[Any]:
    """Get a value from cache if it exists and hasn't expired."""
    key = _cache_key(category, project, resource_id)
    entry = _cache.get(key)
    if entry is None:
        return None
    expires_at, value = entry
    if time.time() > expires_at:
        del _cache[key]
        return None
    return value


def set_cached(category: str, project: str, resource_id: int | str, value: Any, ttl: Optional[float] = None) -> None:
    """Store a value in cache with TTL."""
    key = _cache_key(category, project, resource_id)
    expires_at = time.time() + (ttl or _DEFAULT_TTL)
    _cache[key] = (expires_at, value)


def get_pipeline_info(project: str, pipeline_id: int) -> Optional[dict]:
    """Get cached pipeline info."""
    return get_cached("pipeline_info", project, pipeline_id)


def set_pipeline_info(project: str, pipeline_id: int, info: dict) -> None:
    """Cache pipeline info (immutable once completed)."""
    set_cached("pipeline_info", project, pipeline_id, info)


def get_pipeline_jobs(project: str, pipeline_id: int) -> Optional[list[dict]]:
    """Get cached pipeline jobs list."""
    return get_cached("pipeline_jobs", project, pipeline_id)


def set_pipeline_jobs(project: str, pipeline_id: int, jobs: list[dict]) -> None:
    """Cache pipeline jobs (immutable once completed)."""
    set_cached("pipeline_jobs", project, pipeline_id, jobs)


def get_pipeline_history(project: str, ref: str) -> Optional[list[dict]]:
    """Get cached pipeline history (shorter TTL — 1 hour)."""
    return get_cached("pipeline_history", project, ref)


def set_pipeline_history(project: str, ref: str, history: list[dict]) -> None:
    """Cache pipeline history with 1-hour TTL."""
    set_cached("pipeline_history", project, ref, history, ttl=3600)


def clear_cache() -> None:
    """Clear all cached entries (useful for testing)."""
    _cache.clear()


def cache_stats() -> dict:
    """Return cache statistics for diagnostics."""
    now = time.time()
    total = len(_cache)
    expired = sum(1 for _, (exp, _) in _cache.items() if now > exp)
    return {"total_entries": total, "expired": expired, "active": total - expired}
