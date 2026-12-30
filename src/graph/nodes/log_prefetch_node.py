"""
Log Prefetch Node
==================
Runs early in the pipeline (after resolve_components, before agents).
Fetches ALL logs for the investigation window via BigQuery and caches them
in state["log_cache"] so downstream nodes (gcp_node, t0_root_candidate) don't
need separate API calls.

If BigQuery is unavailable, stores an empty cache — downstream nodes fall back
to their existing Cloud Logging API approach automatically.
"""

import time
from src.common.logger import get_logger
from src.common.errors import safe_node
from src.state.incident_state import IncidentState
from src.core.config import GCP_PROJECTS
from src.core.node_events import node_started, node_completed
from src.core.event_stream import Stage

logger = get_logger()


@safe_node("log_prefetch", fallback={"log_cache": {}})
def log_prefetch_node(state: IncidentState) -> dict:
    """
    Prefetch all logs for the investigation window via BigQuery.
    Stores result in state["log_cache"] for gcp_node and t0 detector.
    """
    run_id = state.get("run_id") or ""
    node_started(run_id, Stage.EVIDENCE_COLLECTION, "Prefetching logs from BigQuery")

    # Determine service and window
    parsed = state.get("parsed_input", {})
    service = parsed.get("service_name") or state.get("resolved_k8s_name") or ""
    namespace = parsed.get("namespace") or state.get("namespace") or "production"

    if not service:
        logger.info("[log_prefetch] no service resolved, skipping BQ prefetch")
        node_completed(run_id, Stage.EVIDENCE_COLLECTION, "Log prefetch skipped (no service)")
        return {"log_cache": {}}

    # Get investigation window
    incident_window = state.get("incident_window")
    if incident_window:
        start_time = incident_window.gcp_start()
        end_time = incident_window.gcp_end()
    else:
        # Fallback — use time_range from parsed input
        from datetime import datetime, timedelta, timezone
        time_range = parsed.get("time_range", "30m")
        now = datetime.now(timezone.utc)
        # Parse time_range
        minutes = 30
        tr = time_range.strip().lower()
        if tr.endswith("m"):
            try: minutes = int(tr[:-1])
            except: pass
        elif tr.endswith("h"):
            try: minutes = int(tr[:-1]) * 60
            except: pass
        start_time = (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_time = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Try BigQuery fetch
    from src.integrations.gcp.bigquery_logs import fetch_logs, is_available

    if not is_available():
        logger.info("[log_prefetch] BigQuery not available, downstream will use Cloud Logging API")
        node_completed(run_id, Stage.EVIDENCE_COLLECTION, "Log prefetch skipped (BQ unavailable)")
        return {"log_cache": {}}

    t0 = time.time()
    entries = fetch_logs(
        service_name=service,
        namespace=namespace,
        start_time=start_time,
        end_time=end_time,
        severity_filter="",  # Get ALL severities — T0 needs WARNING/INFO too
        max_rows=0,  # Use BQ_MAX_ROWS from config (default 20000)
    )
    elapsed = time.time() - t0

    if entries is None:
        # BQ failed (auth, timeout, freshness gap) — downstream will fallback
        logger.info(f"[log_prefetch] BQ returned None after {elapsed:.2f}s, downstream will use Cloud Logging")
        node_completed(run_id, Stage.EVIDENCE_COLLECTION, "Log prefetch skipped (BQ returned None)")
        return {"log_cache": {}}

    cache = {
        "entries": entries,
        "service": service,
        "namespace": namespace,
        "window": {"start": start_time, "end": end_time},
        "source": "bigquery",
        "total_entries": len(entries),
        "fetch_time_s": round(elapsed, 2),
    }

    logger.info(
        f"[log_prefetch] cached {len(entries)} entries for {service} "
        f"({start_time} → {end_time}) in {elapsed:.2f}s via BigQuery"
    )
    node_completed(
        run_id, Stage.EVIDENCE_COLLECTION,
        f"Prefetched {len(entries)} log entries in {elapsed:.1f}s (BigQuery)",
        metadata={"entries": len(entries), "source": "bigquery", "time_s": round(elapsed, 2)},
    )

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_log_prefetch
        trace_state = dict(state)
        trace_state["log_cache"] = cache
        trace_log_prefetch(trace_state, duration_s=elapsed)
    except Exception:
        pass

    return {"log_cache": cache}
