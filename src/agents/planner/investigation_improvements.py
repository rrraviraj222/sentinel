"""
Investigation Code Improvements
=================================
Security, performance, and reliability enhancements for the investigation pipeline.
"""

import hashlib as _hashlib
from datetime import datetime, timedelta, timezone
from typing import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError

# ── Input Sanitization ─────────────────────────────────────────────────────────

def sanitize_investigation_input(text: str, max_length: int = 500) -> str:
    """Sanitize user input to investigation planner to prevent prompt injection."""
    if not isinstance(text, str):
        text = str(text)
    # Truncate to prevent excessively long inputs
    text = text[:max_length]
    # Remove dangerous characters and patterns
    text = text.replace("\n\n", " | ").replace("\n", " ")
    text = text.replace("\\", "")  # No escape sequences
    return text.strip()


# ── Query Deduplication ────────────────────────────────────────────────────────

_EVIDENCE_CACHE = {}


def deduplicate_evidence(evidence: list[dict]) -> list[dict]:
    """Remove duplicate evidence items by content hash."""
    seen = set()
    unique = []
    for item in evidence:
        msg = item.get("message", "")
        service = item.get("service", "")
        ts = item.get("timestamp", "")
        content_hash = _hashlib.md5(f"{service}:{ts}:{msg[:100]}".encode()).hexdigest()
        if content_hash not in seen:
            seen.add(content_hash)
            unique.append(item)
    return unique


# ── Timeout Protection for Investigation Steps ─────────────────────────────────

INVESTIGATION_QUERY_TIMEOUT = 60  # seconds per query
INVESTIGATION_T0_TIMEOUT = 120    # seconds for T0 analysis


def run_investigation_step_with_timeout(
    step_fn: Callable,
    *args,
    timeout: int = INVESTIGATION_QUERY_TIMEOUT,
    fallback: dict | None = None,
    step_name: str = "investigation_step",
) -> dict:
    """Execute investigation step with timeout. Returns fallback on timeout."""
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(step_fn, *args)
            result = future.result(timeout=timeout)
            return result
    except FuturesTimeoutError:
        import logging
        logging.getLogger(__name__).warning(
            f"[investigation] {step_name} exceeded {timeout}s timeout"
        )
        return fallback or {"status": "error", "reason": "timeout"}
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(
            f"[investigation] {step_name} failed: {e}"
        )
        return fallback or {"status": "error", "reason": str(e)[:100]}


# ── Efficient Service Query Batching ───────────────────────────────────────────

def batch_service_queries(
    services: list[str],
    query_fn: Callable,
    batch_size: int = 5,
    early_stop_threshold: int = 100,
) -> list[dict]:
    """
    Query services in batches. Stop early if sufficient evidence collected.
    Returns combined results from all batches.
    """
    all_results = []
    for i in range(0, len(services), batch_size):
        batch = services[i : i + batch_size]
        batch_results = query_fn(batch)
        all_results.extend(batch_results)
        
        # Early stopping: if we have enough evidence, don't query remaining services
        if len(all_results) >= early_stop_threshold:
            import logging
            logging.getLogger(__name__).info(
                f"[investigation] early stop: collected {len(all_results)} results, "
                f"processed {i + len(batch)}/{len(services)} services"
            )
            break
    
    return deduplicate_evidence(all_results)


# ── Dependency Map Caching ─────────────────────────────────────────────────────

_DEPENDENCY_MAP_CACHE = None
_DEPENDENCY_MAP_TTL = 300  # 5 minutes
_DEPENDENCY_MAP_CACHED_AT = None


def get_cached_dependency_map() -> dict:
    """Load dependency map with caching. Refreshes after TTL."""
    global _DEPENDENCY_MAP_CACHE, _DEPENDENCY_MAP_CACHED_AT
    now = datetime.now(timezone.utc)
    
    if _DEPENDENCY_MAP_CACHE is None or (
        _DEPENDENCY_MAP_CACHED_AT and
        (now - _DEPENDENCY_MAP_CACHED_AT).total_seconds() > _DEPENDENCY_MAP_TTL
    ):
        from src.integrations.knowledge_graph.dependency_core import load_dependency_map
        _DEPENDENCY_MAP_CACHE = load_dependency_map()
        _DEPENDENCY_MAP_CACHED_AT = now
        import logging
        logging.getLogger(__name__).info("[investigation] dependency map refreshed")
    
    return _DEPENDENCY_MAP_CACHE


# ── Safe T0Logger Path Handling ────────────────────────────────────────────────

def sanitize_log_filename(service: str, session_id: str = "") -> str:
    """Sanitize log filename to prevent path injection."""
    service = str(service or "unknown")
    session_id = str(session_id or "")
    
    # Remove all path separators and dangerous characters
    service = service.replace("/", "_").replace("\\", "_").replace(".", "_")[:50]
    session_id = session_id.replace(":", "_").replace("/", "_").replace("\\", "_")[:50]
    
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    if session_id:
        return f"{session_id}_{ts}.log"
    return f"{service}_{ts}.log"


# ── Fallback Analysis Path ─────────────────────────────────────────────────────

def fallback_investigation_result(
    service: str,
    reason: str,
    investigation_anchor: str = "",
) -> dict:
    """Return minimal investigation result when full analysis fails."""
    return {
        "success": False,
        "service": service,
        "reason": reason[:200],
        "investigation_anchor": investigation_anchor or datetime.now(timezone.utc).isoformat(),
        "error_type": "investigation_failed",
        "probable_root_cause": None,
        "ranked_candidates": [],
        "fused_results": [],
    }


# ── Evidence Window Expansion with Limits ──────────────────────────────────────

def calculate_expansion_windows(
    t0: str,
    max_windows: int = 5,
    max_lookback_minutes: int = 120,
) -> list[tuple[str, str]]:
    """
    Calculate adaptive expansion windows with safety limits.
    Returns list of (start, end) ISO timestamp pairs.
    """
    try:
        t0_dt = datetime.fromisoformat(t0.replace("Z", "+00:00"))
        if t0_dt.tzinfo is None:
            t0_dt = t0_dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return []
    
    windows = []
    for i in range(1, max_windows + 1):
        lookback = min(i * 15, max_lookback_minutes)  # 15, 30, 45, 60, ...
        start = t0_dt - timedelta(minutes=lookback)
        end = t0_dt + timedelta(minutes=2)
        windows.append((
            start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ))
    
    return windows
