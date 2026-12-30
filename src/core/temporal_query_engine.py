"""
Temporal Query Engine
======================
Centralized engine for all large-window telemetry queries.

Handles:
- Window chunking (adaptive chunk sizing)
- Concurrency limiting (semaphore per source)
- Retry with exponential backoff on transient errors
- Result merging and deduplication
- Progressive summarization (never passes raw payloads to LLM)
- Partial failure tracking (degraded observability, not failed RCA)

Supported sources: gmp, gcp_logs, trace, k8s_logs, k8s_events
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable

from src.common.logger import get_logger
from src.core.time_window_manager import split_window_iso, _to_utc

logger = get_logger()

# ── Per-source concurrency limits ─────────────────────────────────────────────
_SEMAPHORES: dict[str, threading.Semaphore] = {
    "gmp":        threading.Semaphore(5),
    "gcp_logs":   threading.Semaphore(6),
    "trace":      threading.Semaphore(2),
    "k8s_logs":   threading.Semaphore(2),
    "k8s_events": threading.Semaphore(2),
}
_DEFAULT_SEMAPHORE = threading.Semaphore(2)

# ── Retry config ──────────────────────────────────────────────────────────────
_DEFAULT_RETRY_ON   = ["429", "quota", "rate"]
_DEFAULT_MAX_RETRIES = 3
_BACKOFF_BASE        = 2.0   # 2s, 4s, 8s

# ── Batch threshold ───────────────────────────────────────────────────────────
_BATCH_THRESHOLD_MINUTES = 60


# ── Public API ────────────────────────────────────────────────────────────────

def run_batched_query(
    source: str,
    start_time: str,
    end_time: str,
    query_fn: Callable[[str, str, dict], Any],
    chunk_minutes: int | None = None,
    max_parallel: int | None = None,
    retry_on: list[str] | None = None,
    context: dict | None = None,
) -> dict:
    """
    Execute a telemetry query over a potentially large time window.

    Args:
        source:        One of gmp|gcp_logs|trace|k8s_logs|k8s_events
        start_time:    ISO 8601 UTC string
        end_time:      ISO 8601 UTC string
        query_fn:      Callable(chunk_start, chunk_end, context) -> raw result
        chunk_minutes: Override chunk size (auto-selected if None)
        max_parallel:  Override concurrency limit (uses source default if None)
        retry_on:      List of error substrings that trigger retry
        context:       Extra context passed to query_fn

    Returns:
        {
            "status": "success|partial|failed",
            "source": str,
            "chunks_total": int,
            "chunks_successful": int,
            "chunks_failed": int,
            "merged_results": list,
            "summary": dict,
            "degraded": bool,
            "degradation_reason": str,
        }
    """
    ctx = context or {}
    retry_signals = retry_on or _DEFAULT_RETRY_ON

    try:
        total_minutes = int((_to_utc(end_time) - _to_utc(start_time)).total_seconds() / 60)
    except Exception:
        total_minutes = 0

    chunks = split_window_iso(start_time, end_time, chunk_minutes)
    total = len(chunks)

    logger.info(
        f"[tqe] source={source} total_minutes={total_minutes} "
        f"chunks={total} chunk_minutes={chunk_minutes or 'auto'}"
    )

    if total <= 1:
        # Small window — single query, no batching overhead
        raw = _execute_with_retry(
            source, query_fn, start_time, end_time, ctx, retry_signals
        )
        return _build_result(source, [raw], 1, 0 if _is_success(raw) else 1)

    # Batched execution
    semaphore = _SEMAPHORES.get(source, _DEFAULT_SEMAPHORE)
    if max_parallel is not None:
        semaphore = threading.Semaphore(max_parallel)

    chunk_results: list[tuple[str, str, Any]] = []  # (start, end, result)

    with ThreadPoolExecutor(max_workers=min(total, semaphore._value)) as pool:
        futures = {
            pool.submit(
                _execute_chunk, source, query_fn, cs, ce, ctx, retry_signals, semaphore
            ): (cs, ce)
            for cs, ce in chunks
        }
        for future in as_completed(futures):
            cs, ce = futures[future]
            try:
                result = future.result()
            except Exception as e:
                result = {"status": "error", "error": str(e)}
            chunk_results.append((cs, ce, result))
            logger.info(
                f"[tqe] chunk source={source} start={cs} end={ce} "
                f"status={result.get('status', 'unknown')}"
            )

    successful = sum(1 for _, _, r in chunk_results if _is_success(r))
    failed     = total - successful

    logger.info(
        f"[tqe] source={source} chunks_total={total} "
        f"chunks_successful={successful} chunks_failed={failed}"
    )

    return _build_result(source, [r for _, _, r in chunk_results], successful, failed)


# ── Internal execution ────────────────────────────────────────────────────────

def _execute_chunk(
    source: str,
    query_fn: Callable,
    chunk_start: str,
    chunk_end: str,
    ctx: dict,
    retry_signals: list[str],
    semaphore: threading.Semaphore,
) -> Any:
    with semaphore:
        return _execute_with_retry(source, query_fn, chunk_start, chunk_end, ctx, retry_signals)


def _execute_with_retry(
    source: str,
    query_fn: Callable,
    start: str,
    end: str,
    ctx: dict,
    retry_signals: list[str],
) -> Any:
    for attempt in range(1, _DEFAULT_MAX_RETRIES + 1):
        try:
            result = query_fn(start, end, ctx)
        except Exception as e:
            result = {"status": "error", "error": str(e)}

        if _is_success(result):
            return result

        err = str(result.get("error", ""))
        is_transient = any(sig in err.lower() for sig in retry_signals)

        if is_transient and attempt < _DEFAULT_MAX_RETRIES:
            wait = _BACKOFF_BASE * (2 ** (attempt - 1))
            logger.warning(
                f"[tqe] retry source={source} attempt={attempt} "
                f"wait={wait:.0f}s error={err[:80]}"
            )
            time.sleep(wait)
            continue

        # Non-retryable or exhausted retries
        if is_transient:
            logger.warning(
                f"[tqe] exhausted_retries source={source} "
                f"attempts={_DEFAULT_MAX_RETRIES} marking=degraded"
            )
            return {"status": "degraded", "error": "quota_exceeded_after_retries"}

        return result  # non-transient error, return as-is

    return {"status": "error", "error": "max_retries_exceeded"}


# ── Result building ───────────────────────────────────────────────────────────

def _build_result(
    source: str,
    chunk_results: list[Any],
    successful: int,
    failed: int,
) -> dict:
    """Merge chunk results, deduplicate, summarize, return structured output."""
    merged = _merge_results(source, chunk_results)
    deduped = _deduplicate(source, merged)
    summary = _summarize(source, deduped)
    compressed = _compress(source, deduped)

    total = successful + failed
    if failed == 0:
        status = "success"
    elif successful > 0:
        status = "partial"
    else:
        status = "failed"

    degraded = failed > 0
    degradation_reason = ""
    if degraded:
        degradation_reason = (
            f"quota_limit" if any(
                "quota" in str(r.get("error", "")).lower()
                for r in chunk_results if isinstance(r, dict)
            ) else "query_errors"
        )

    logger.info(
        f"[tqe] result source={source} status={status} "
        f"merged={len(deduped)} degraded={degraded}"
    )

    return {
        "status": status,
        "source": source,
        "chunks_total": total,
        "chunks_successful": successful,
        "chunks_failed": failed,
        "merged_results": compressed,   # compressed for LLM consumption
        "summary": summary,
        "degraded": degraded,
        "degradation_reason": degradation_reason,
    }


# ── Merge strategies per source ───────────────────────────────────────────────

def _merge_results(source: str, chunk_results: list[Any]) -> list:
    """Extract raw items from chunk results based on source type."""
    merged = []
    for r in chunk_results:
        if not isinstance(r, dict) or not _is_success(r):
            continue
        if source == "gmp":
            # Prometheus shape: data.result[0].values = [[ts, val], ...]
            series = r.get("data", {}).get("result", [])
            for s in series:
                merged.extend(s.get("values", []))
        elif source in ("gcp_logs", "k8s_logs", "k8s_events"):
            # List of log/event dicts
            items = r.get("items") or r.get("results") or r.get("data") or []
            if isinstance(items, list):
                merged.extend(items)
            elif isinstance(items, str):
                merged.append({"text": items})
        elif source == "trace":
            items = r.get("spans") or r.get("traces") or r.get("data") or []
            if isinstance(items, list):
                merged.extend(items)
    return merged


def _deduplicate(source: str, items: list) -> list:
    """Remove duplicate items based on source-specific key."""
    if not items:
        return items

    seen: set = set()
    deduped = []

    for item in items:
        if source == "gmp":
            # [timestamp, value] pairs — dedupe by timestamp
            key = str(item[0]) if isinstance(item, (list, tuple)) and item else str(item)
        elif isinstance(item, dict):
            key = (
                item.get("timestamp", "")
                or item.get("insertId", "")
                or item.get("span_id", "")
                or str(item)[:100]
            )
        else:
            key = str(item)[:100]

        if key not in seen:
            seen.add(key)
            deduped.append(item)

    return deduped


# ── Summarization per source ──────────────────────────────────────────────────

def _summarize(source: str, items: list) -> dict:
    """Build a compact summary appropriate for the source type."""
    if not items:
        return {"sample_count": 0}

    if source == "gmp":
        return _summarize_metrics(items)
    elif source in ("gcp_logs", "k8s_logs"):
        return _summarize_logs(items)
    elif source == "k8s_events":
        return _summarize_events(items)
    elif source == "trace":
        return _summarize_traces(items)
    return {"sample_count": len(items)}


def _summarize_metrics(values: list) -> dict:
    floats = []
    for item in values:
        try:
            floats.append(float(item[1]) if isinstance(item, (list, tuple)) else float(item))
        except Exception:
            pass
    if not floats:
        return {"sample_count": 0}

    avg = sum(floats) / len(floats)
    spike_threshold = avg * 2.0
    spike_points = [
        {"timestamp": values[i][0] if isinstance(values[i], (list, tuple)) else i, "value": v}
        for i, v in enumerate(floats) if v >= spike_threshold
    ]
    return {
        "min": round(min(floats), 3),
        "max": round(max(floats), 3),
        "avg": round(avg, 3),
        "sample_count": len(floats),
        "spike_count": len(spike_points),
        "spike_points": spike_points[:5],
        "first_spike_at": spike_points[0]["timestamp"] if spike_points else None,
        "last_spike_at":  spike_points[-1]["timestamp"] if spike_points else None,
    }


def _summarize_logs(items: list) -> dict:
    severities: dict[str, int] = {}
    services: dict[str, int] = {}
    errors: list[str] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity", "INFO")).upper()
        severities[sev] = severities.get(sev, 0) + 1
        svc = item.get("service", "")
        if svc:
            services[svc] = services.get(svc, 0) + 1
        if sev in ("ERROR", "CRITICAL") and len(errors) < 5:
            msg = item.get("message", item.get("text", ""))[:120]
            ts  = item.get("timestamp", "")
            if msg:
                errors.append(f"{ts} {msg}" if ts else msg)

    return {
        "sample_count": len(items),
        "severity_counts": severities,
        "top_services": dict(sorted(services.items(), key=lambda x: x[1], reverse=True)[:5]),
        "top_errors": errors,
    }


def _summarize_events(items: list) -> dict:
    reasons: dict[str, int] = {}
    warnings = 0

    for item in items:
        if not isinstance(item, dict):
            continue
        reason = item.get("reason", "")
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
        if item.get("type", "").lower() == "warning":
            warnings += 1

    return {
        "sample_count": len(items),
        "warning_count": warnings,
        "top_reasons": dict(sorted(reasons.items(), key=lambda x: x[1], reverse=True)[:5]),
    }


def _summarize_traces(items: list) -> dict:
    error_spans = 0
    services: dict[str, int] = {}
    latencies: list[float] = []

    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("status", "").lower() in ("error", "failed"):
            error_spans += 1
        svc = item.get("service", "")
        if svc:
            services[svc] = services.get(svc, 0) + 1
        lat = item.get("duration_ms", 0)
        if lat:
            latencies.append(float(lat))

    return {
        "sample_count": len(items),
        "error_spans": error_spans,
        "top_services": dict(sorted(services.items(), key=lambda x: x[1], reverse=True)[:5]),
        "p95_latency_ms": round(sorted(latencies)[int(len(latencies) * 0.95)], 1) if latencies else None,
        "max_latency_ms": round(max(latencies), 1) if latencies else None,
    }


# ── Compression (trim raw data for LLM) ──────────────────────────────────────

def _compress(source: str, items: list, max_items: int = 20) -> list:
    """Trim raw items to max_items, prioritising anomalies."""
    if len(items) <= max_items:
        return items

    if source == "gmp":
        return _trim_metric_spikes(items, max_items)

    # For logs/events/traces: keep first 5 + last 5 + up to 10 highest-severity
    head = items[:5]
    tail = items[-5:]
    middle_pool = items[5:-5]

    high_sev = [
        i for i in middle_pool
        if isinstance(i, dict) and str(i.get("severity", "")).upper() in ("ERROR", "CRITICAL", "WARNING")
    ][:10]

    combined = head + high_sev + tail
    # Deduplicate while preserving order
    seen: set = set()
    result = []
    for item in combined:
        key = str(item)[:80]
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result[:max_items]


def _trim_metric_spikes(values: list, max_points: int = 20) -> list:
    """Keep first + last + top spike points from metric series."""
    if len(values) <= max_points:
        return values

    floats = []
    for item in values:
        try:
            floats.append(float(item[1]) if isinstance(item, (list, tuple)) else float(item))
        except Exception:
            floats.append(0.0)

    avg = sum(floats) / len(floats) if floats else 0.0
    spike_threshold = avg * 2.0

    spike_indices = sorted(
        [i for i, v in enumerate(floats) if v >= spike_threshold],
        key=lambda i: floats[i], reverse=True,
    )[:5]

    keep = {0, len(values) - 1}
    keep.update(spike_indices)

    step = max(1, len(values) // (max_points - len(keep)))
    for i in range(0, len(values), step):
        if len(keep) >= max_points:
            break
        keep.add(i)

    return [values[i] for i in sorted(keep)]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _is_success(result: Any) -> bool:
    if not isinstance(result, dict):
        return bool(result)
    status = result.get("status", "")
    return status in ("success", "partial") or (
        status == "" and "error" not in result and "data" in result
    )
