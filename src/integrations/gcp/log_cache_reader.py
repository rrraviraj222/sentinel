"""
Log Cache Reader
=================
Provides cached log entries from BigQuery prefetch (state["log_cache"]).
Used by gcp_node and gcp_incident_investigator to avoid redundant Cloud Logging API calls.

If cache is available, filters and returns entries from it.
If not, returns None — caller falls back to existing Cloud Logging API path.
"""

from src.common.logger import get_logger

logger = get_logger()


def get_cached_entries_for_alias(
    log_cache: dict,
    alias: str,
    min_severity: str = "ERROR",
) -> list[dict] | None:
    """
    Get log entries for a specific alias from the BQ log cache.

    Args:
        log_cache: The state["log_cache"] dict from log_prefetch_node
        alias: Service/container alias to filter for
        min_severity: Minimum severity ("ERROR" or "WARNING")

    Returns:
        List of matching entries if cache is available and has data.
        None if cache is empty/unavailable (caller should fall back to Cloud Logging).
    """
    if not log_cache or log_cache.get("source") != "bigquery":
        return None

    entries = log_cache.get("entries")
    if not entries:
        return None

    sev_set = _severity_set(min_severity)
    alias_lower = alias.lower()

    matched = [
        e for e in entries
        if e.get("severity", "") in sev_set
        and _matches_alias(e, alias_lower)
    ]

    logger.info(f"[log_cache] alias={alias} severity>={min_severity} matched={len(matched)}/{len(entries)}")
    return matched


def get_all_cached_entries(
    log_cache: dict,
    min_severity: str = "",
) -> list[dict] | None:
    """
    Get all log entries from cache, optionally filtered by severity.
    Used by T0 detector which needs all services/all severities.

    Args:
        log_cache: The state["log_cache"] dict
        min_severity: "" = all, "WARNING" = WARNING+ERROR+CRITICAL

    Returns:
        List of entries if cache available, None otherwise.
    """
    if not log_cache or log_cache.get("source") != "bigquery":
        return None

    entries = log_cache.get("entries")
    if not entries:
        return None

    if not min_severity:
        return entries

    sev_set = _severity_set(min_severity)
    return [e for e in entries if e.get("severity", "") in sev_set]


def _severity_set(min_severity: str) -> set[str]:
    """Convert a minimum severity to the set of severities >= it."""
    if min_severity == "ERROR":
        return {"ERROR", "CRITICAL", "ALERT", "EMERGENCY"}
    elif min_severity == "WARNING":
        return {"WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY"}
    return {"DEFAULT", "DEBUG", "INFO", "NOTICE", "WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY"}


def _matches_alias(entry: dict, alias_lower: str) -> bool:
    """Check if a log entry matches a given alias (container_name or service_name)."""
    labels = entry.get("resource", {}).get("labels", {})
    container = labels.get("container_name", "").lower()
    service = labels.get("service_name", "").lower()
    return container == alias_lower or service == alias_lower
