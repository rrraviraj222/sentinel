"""
GMP Rate Limiter
=================
Wraps all GMP queries with:
- Semaphore: max 3 parallel foreground queries
- Background semaphore: max 1 parallel (registry enrichment never competes with investigations)
- Retry on HTTP 429 with exponential backoff (2s, 4s, 8s)
- Batched querying for large windows (splits into chunks)
- Degraded fallback after max retries — never crashes investigation
"""

import threading
import time
from src.common.logger import get_logger

logger = get_logger()

_MAX_PARALLEL            = 5
_BACKGROUND_MAX_PARALLEL = 1
_MAX_RETRIES             = 3
_BACKOFF_BASE            = 2.0

# Foreground semaphore — used by all investigation queries
_semaphore = threading.Semaphore(_MAX_PARALLEL)

# Background semaphore — used by registry metric discovery
# Keeps background enrichment from consuming all GMP quota during an active investigation
_background_semaphore = threading.Semaphore(_BACKGROUND_MAX_PARALLEL)


def query_gmp_safe(
    project_id: str,
    promql: str,
    start_time: str,
    end_time: str,
    step: str = "5m",
    background: bool = False,
) -> dict:
    """
    Safe GMP query wrapper.
    - background=True uses the 1-slot background semaphore so registry enrichment
      never competes with foreground investigation queries.
    - Retries on 429 with exponential backoff.
    - Returns degraded result after max retries — never raises.

    Returns Prometheus-compatible shape:
    {"status": "success"|"error"|"degraded", "source": "gmp", "data": {"result": [...]}}
    """
    from src.integrations.gcp.gmp_metrics import _query_gmp

    logger.info(
        f"[gmp_query] project={project_id} "
        f"start={start_time} end={end_time} "
        f"query={promql[:80]}"
    )

    sem = _background_semaphore if background else _semaphore

    with sem:
        for attempt in range(1, _MAX_RETRIES + 1):
            try:
                result = _query_gmp(project_id, promql, start_time, end_time, step)
            except Exception as e:
                logger.warning(f"[gmp_rate_limit] exception on attempt={attempt}: {e}")
                result = {"error": str(e)}

            if "error" not in result:
                series = result.get("data", {}).get("result", [])
                return {
                    "status": "success",
                    "source": "gmp",
                    "data": {"result": series},
                }

            err = result["error"]

            if "429" in str(err):
                if attempt < _MAX_RETRIES:
                    wait = _BACKOFF_BASE * (2 ** (attempt - 1))
                    logger.warning(
                        f"[gmp_rate_limit] retry attempt={attempt} wait={wait:.0f}s "
                        f"reason=HTTP_429"
                    )
                    time.sleep(wait)
                    continue
                else:
                    logger.warning(
                        f"[gmp_rate_limit] failed_after_retries=true "
                        f"attempts={_MAX_RETRIES} marking=degraded"
                    )
                    return {
                        "status": "degraded",
                        "source": "gmp",
                        "data": {"result": []},
                        "error": "quota_exceeded_after_retries",
                    }

            # Non-429 error — fail immediately
            logger.warning(f"[gmp_rate_limit] non_retryable error={err[:120]}")
            return {
                "status": "error",
                "source": "gmp",
                "data": {"result": []},
                "error": err,
            }

    return {"status": "error", "source": "gmp", "data": {"result": []}, "error": "semaphore_error"}


def query_gmp_batched(
    project_id: str,
    promql: str,
    start_time: str,
    end_time: str,
    step: str = "5m",
    background: bool = False,
) -> dict:
    """
    Batched GMP query — delegates to TemporalQueryEngine.
    Splits large windows into chunks, merges, deduplicates, summarizes.
    Returns partial success if some chunks fail due to quota.
    """
    from src.core.temporal_query_engine import run_batched_query

    def _gmp_chunk_fn(chunk_start: str, chunk_end: str, ctx: dict) -> dict:
        return query_gmp_safe(
            ctx["project_id"], ctx["promql"], chunk_start, chunk_end,
            ctx["step"], background=ctx.get("background", False),
        )

    result = run_batched_query(
        source="gmp",
        start_time=start_time,
        end_time=end_time,
        query_fn=_gmp_chunk_fn,
        context={"project_id": project_id, "promql": promql, "step": step, "background": background},
    )

    merged = result.get("merged_results", [])
    return {
        "status": result["status"],
        "source": "gmp",
        "data": {"result": [{"values": merged}] if merged else []},
        "summary": result.get("summary", {}),
        "successful_chunks": result["chunks_successful"],
        "failed_chunks": result["chunks_failed"],
        "reason": result.get("degradation_reason", ""),
    }
