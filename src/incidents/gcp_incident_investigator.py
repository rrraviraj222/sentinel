from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

# Also get the investigation-file logger so our debug lines appear in logs/app/<inv>.log
from src.common.logger import get_logger as _get_inv_logger
_inv_logger = _get_inv_logger()

from src.incidents.t0_detector import analyze_t0, format_temporal_precursor_chain
from src.incidents.metrics_signals import (
    fetch_metric_events_for_services,
    fetch_metric_range_events_for_services,
)
from src.incidents.evidence_fusion import fuse_evidence, format_fused_evidence
from src.incidents.incident_config import (
    get_expansion_steps, get_confidence_threshold, get_boost_overrides,
    get_signal_weights, get_fusion_config,
)
from src.incidents.trace_correlation import (
    format_trace_analysis,
    generate_trace_mermaid,
    group_by_trace_id,
    rank_traces,
)
from src.integrations.gcp.gcp_logging import _query_logs
from src.integrations.knowledge_graph.dependency_core import (
    load_dependency_map,
    correlate_incident_with_deployments,
    search_incident_memory,
)
from src.core.config import GCP_PROJECTS, DEFAULT_NAMESPACE
from src.agents.planner.investigation_improvements import (
    sanitize_log_filename,
    get_cached_dependency_map,
    deduplicate_evidence,
    calculate_expansion_windows,
)

_T0_LOG_DIR = Path("logs/t0")
_T0_LOG_DIR.mkdir(parents=True, exist_ok=True)


def _dump_t0_raw_logs(service: str, events: list[dict], session_id: str = "") -> None:
    """Write raw T0 broad signal events to logs/gcp_raw/<session_id>_t0.jsonl."""
    if not events:
        return
    try:
        from src.core.log_shipper import ship_and_index
        out_dir = Path("logs/gcp_raw")
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        _sid = session_id.split(":")[-1] if session_id else ""
        fname = f"{_sid}_t0.jsonl" if _sid else f"{service}_t0_{ts}.jsonl"
        out_file = out_dir / fname
        with open(out_file, "w", encoding="utf-8") as f:
            for entry in events:
                f.write(json.dumps(entry, default=str) + "\n")
        logging.getLogger(__name__).info(
            f"[t0] raw logs dumped: {out_file} ({len(events)} entries)"
        )
        s3_key = ship_and_index(out_file, meta={"service": service, "type": "gcp_raw_t0"})
        if s3_key and session_id:
            try:
                from src.ui.session_store import SESSIONS_DIR, _INDEX_FILE
                import json as _j2
                sid = session_id.split(":")[-1] if ":" in session_id else session_id
                for user_dir in SESSIONS_DIR.iterdir():
                    if not user_dir.is_dir():
                        continue
                    idx_path = user_dir / _INDEX_FILE
                    if not idx_path.exists():
                        continue
                    entries_idx = _j2.loads(idx_path.read_text(encoding="utf-8"))
                    for e in entries_idx:
                        if e.get("id") == sid:
                            e.setdefault("s3_logs", {})["gcp_raw_t0"] = s3_key
                            idx_path.write_text(_j2.dumps(entries_idx, default=str), encoding="utf-8")
                            break
            except Exception as e_idx:
                import logging as _lg
                _lg.getLogger(__name__).warning(f"[gcp_raw] session index update failed: {e_idx}")
    except Exception as e:
        logging.getLogger(__name__).warning(f"[t0] raw log dump failed: {e}")


class T0Logger:
    """Per-request structured logger for the T0 investigation pipeline.
    Writes one JSON-lines file per request to logs/t0/<service>_<timestamp>.log
    so every step, timing, and result is traceable.
    """

    def __init__(self, service: str, anchor: str, session_id: str = ""):
        safe_filename = sanitize_log_filename(service, session_id)
        self._path = _T0_LOG_DIR / safe_filename
        self._start = time.time()
        self._step_start = time.time()
        self._service = service
        self._anchor = anchor
        self._session_id = session_id
        self._write({"event": "start", "service": service, "anchor": anchor})

    def step(self, name: str, **kwargs):
        elapsed = round(time.time() - self._step_start, 3)
        self._step_start = time.time()
        self._write({"event": "step", "step": name, "elapsed_s": elapsed, **kwargs})

    def detail(self, name: str, **kwargs):
        """Log detailed intermediate data inside a step."""
        self._write({"event": "detail", "name": name, **kwargs})

    def result(self, name: str, **kwargs):
        self._write({"event": "result", "step": name, **kwargs})

    def done(self, success: bool, reason: str = ""):
        total = round(time.time() - self._start, 3)
        self._write({"event": "done", "success": success, "reason": reason, "total_s": total})
        try:
            from src.core.log_shipper import ship_and_index
            s3_key = ship_and_index(self._path, meta={
                "service": self._service,
                "anchor": self._anchor,
                "success": success,
                "total_s": total,
            })
            if s3_key and self._session_id:
                try:
                    from src.ui.session_store import SESSIONS_DIR, _INDEX_FILE
                    import json as _j
                    sid = self._session_id.split(":")[-1] if ":" in self._session_id else self._session_id
                    for user_dir in SESSIONS_DIR.iterdir():
                        if not user_dir.is_dir():
                            continue
                        idx_path = user_dir / _INDEX_FILE
                        if not idx_path.exists():
                            continue
                        entries = _j.loads(idx_path.read_text(encoding="utf-8"))
                        for e in entries:
                            if e.get("id") == sid:
                                e.setdefault("s3_logs", {})["t0"] = s3_key
                                idx_path.write_text(_j.dumps(entries, default=str), encoding="utf-8")
                                break
                except Exception as e:
                    import logging as _lg
                    _lg.getLogger(__name__).warning(f"[log_shipper] session index update failed: {e}")
        except Exception:
            pass

    def _write(self, data: dict):
        try:
            data["ts"] = datetime.now(timezone.utc).isoformat()
            with self._path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(data) + "\n")
        except Exception:
            pass  # never block investigation if logging fails



def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _gcp_time_filter(start: str, end: str) -> str:
    return f'timestamp>="{start}" AND timestamp<="{end}"'


# =========================================================
# DEPENDENCY HELPERS
# =========================================================

def _get_outgoing(service: str) -> list[str]:
    dep_map = get_cached_dependency_map()
    return [
        e["to"] for e in dep_map.get("edges", [])
        if e.get("from") == service and not e.get("stale")
    ]


def _get_incoming(service: str) -> list[str]:
    dep_map = get_cached_dependency_map()
    return [
        e["from"] for e in dep_map.get("edges", [])
        if e.get("to") == service and not e.get("stale")
    ]


# =========================================================
# BUILD SERVICE INVESTIGATION SCOPE
# =========================================================

def build_service_scope(service_name: str) -> list[str]:
    services = {service_name}
    services.update(_get_outgoing(service_name))
    services.update(_get_incoming(service_name))
    return sorted(services)


# =========================================================
# GCP LOG FETCHING
# =========================================================

def _service_filter(service: str, namespace: str = "") -> str:
    svc_clause = (
        f'(resource.labels.container_name="{service}"'
        f' OR resource.labels.service_name="{service}"'
        f' OR labels."k8s-pod/app_kubernetes_io/name"="{service}")'
    )
    if namespace:
        return f'({svc_clause} AND resource.labels.namespace_name="{namespace}")'
    return svc_clause


def _normalize_entry(entry: dict, service: str) -> dict:
    """Flatten a GCP log entry to the shape normalize_event() expects."""
    labels = entry.get("resource", {}).get("labels", {})
    detected_service = (
        labels.get("container_name")
        or labels.get("service_name")
        or service
    )
    return {
        "timestamp": entry.get("timestamp", _iso(_now())),
        "service": detected_service,
        "severity": entry.get("severity", "ERROR"),
        "message": (
            entry.get("textPayload", "")
            or str(entry.get("jsonPayload", ""))
        ),
        "trace_id": entry.get("trace", "").split("/")[-1] if entry.get("trace") else "",
    }


def _fetch_logs_for_service(
    service: str,
    start_time: str,
    end_time: str,
    limit: int,
    projects: list[str],
    namespace: str = "",
) -> list[dict]:
    # No severity filter — application log levels vary by framework and language.
    # .NET OOM/MassTransit death may arrive at DEFAULT or WARNING in GCP.
    # LLM classifies signal importance after fetch, not before.
    time_filter = _gcp_time_filter(start_time, end_time)
    log_filter = f"{time_filter} AND {_service_filter(service, namespace)}"
    results = []
    for project_id in projects:
        try:
            entries = _query_logs(project_id, log_filter, limit)
            if entries and "error" not in entries[0]:
                results.extend(_normalize_entry(e, service) for e in entries)
        except Exception:
            continue
    return results


def fetch_broad_signals(
    services: list[str],
    start_time: str,
    end_time: str,
    projects: list[str],
    namespace: str = "",
) -> list[dict]:
    """Fetch broad GCP log signals using TemporalQueryEngine for large windows."""
    from src.core.temporal_query_engine import run_batched_query

    all_events = []
    for service in services:
        def _log_chunk_fn(chunk_start: str, chunk_end: str, ctx: dict) -> dict:
            logs = _fetch_logs_for_service(
                ctx["service"], chunk_start, chunk_end,
                limit=300, projects=ctx["projects"],
                namespace=ctx.get("namespace", ""),
            )
            return {"status": "success", "items": logs} if logs is not None else {"status": "error"}

        result = run_batched_query(
            source="gcp_logs",
            start_time=start_time,
            end_time=end_time,
            query_fn=_log_chunk_fn,
            context={"service": service, "projects": projects, "namespace": namespace},
        )
        all_events.extend(result.get("merged_results") or [])
    return all_events


def fetch_focused_logs(
    services: list[str],
    start_time: str,
    end_time: str,
    projects: list[str],
    namespace: str = "",
) -> list[dict]:
    """Fetch focused GCP logs using TemporalQueryEngine."""
    from src.core.temporal_query_engine import run_batched_query

    all_events = []
    for service in services:
        def _focused_chunk_fn(chunk_start: str, chunk_end: str, ctx: dict) -> dict:
            logs = _fetch_logs_for_service(
                ctx["service"], chunk_start, chunk_end,
                limit=150, projects=ctx["projects"],
                namespace=ctx.get("namespace", ""),
            )
            return {"status": "success", "items": logs} if logs is not None else {"status": "error"}

        result = run_batched_query(
            source="gcp_logs",
            start_time=start_time,
            end_time=end_time,
            query_fn=_focused_chunk_fn,
            context={"service": service, "projects": projects, "namespace": namespace},
        )
        all_events.extend(result.get("merged_results") or [])
    return all_events


# =========================================================
# TRACE EVENT EXTRACTION
# =========================================================

def extract_trace_events(logs: list[dict]) -> list[dict]:
    """Extract events that carry a trace_id from normalized log entries."""
    return [
        {
            "trace_id":      item.get("trace_id") or "",
            "span_id":       item.get("span_id") or "",
            "parent_span_id": item.get("parent_span_id") or "",
            "service":       item.get("service") or "unknown",
            "timestamp":     item.get("timestamp") or "",
            "endpoint":      item.get("endpoint") or "",
            "status_code":   item.get("status_code") or "",
            "latency_ms":    item.get("latency_ms") or 0,
            "message":       item.get("message") or "",
        }
        for item in logs
        if item.get("trace_id")
    ]


# =========================================================
# PRECURSOR CONFIDENCE SCORING
# =========================================================

# _PRECURSOR_SIGNAL_WEIGHTS loaded from config — same table as signal_weights
_PRECURSOR_SIGNAL_WEIGHTS = get_signal_weights()


def calculate_precursor_confidence(precursor_events: list[dict]) -> float:
    score = 0.0
    seen_services: set[str] = set()
    for event in precursor_events:
        score += _PRECURSOR_SIGNAL_WEIGHTS.get(event.get("signal_type", "unknown"), 0.10)
        seen_services.add(event.get("service", "unknown"))
    score += len(seen_services) * get_fusion_config("source_diversity_bonus", 0.10)
    return round(min(score / 10, 1.0), 2)


# =========================================================
# ADAPTIVE WINDOW EXPANSION
# =========================================================

_EXPANSION_STEPS      = get_expansion_steps()
_CONFIDENCE_THRESHOLD = get_confidence_threshold()


def adaptive_window_investigation(
    services: list[str],
    t0: str,
    projects: list[str],
    t0_log: "T0Logger | None" = None,
    all_services: list[str] | None = None,
    namespace: str = "",
) -> dict:
    """Run focused log queries around T0 with expanding windows.
    all_services: the full alias list including components — if provided,
    used for log fetching instead of just the dependency-map scope.
    """
    query_services = all_services or services
    t0_dt = datetime.fromisoformat(t0.replace("Z", "+00:00"))
    if t0_dt.tzinfo is None:
        t0_dt = t0_dt.replace(tzinfo=timezone.utc)

    best_result: dict | None = None
    best_confidence = 0.0

    for minutes in _EXPANSION_STEPS:
        start = _iso(t0_dt - timedelta(minutes=minutes))
        end = _iso(t0_dt + timedelta(minutes=2))

        logs = fetch_focused_logs(
            services=query_services,
            start_time=start,
            end_time=end,
            projects=projects,
            namespace=namespace,
        )
        analysis = analyze_t0(logs, no_log=True)  # intermediate probe, no detector log
        confidence = calculate_precursor_confidence(analysis.get("precursor_events", []))

        if t0_log:
            from collections import Counter
            sig_counts = Counter(e.get("signal_type", "unknown") for e in logs)
            t0_log.detail("adaptive_window_attempt",
                window_minutes=minutes,
                window_start=start,
                window_end=end,
                logs_fetched=len(logs),
                per_signal=dict(sig_counts.most_common()),
                t0_detected=analysis.get("t0"),
                confidence=confidence,
                precursor_count=len(analysis.get("precursor_events", [])),
                ranked_services=[
                    {"service": r["service"], "score": r["score"], "signals": r["signals"]}
                    for r in analysis.get("ranked_services", [])[:5]
                ],
                precursors=[
                    {"ts": e["timestamp"][:19], "service": e["service"],
                     "signal": e["signal_type"], "msg": e["message"][:100]}
                    for e in analysis.get("precursor_events", [])[:10]
                ],
            )

        analysis["adaptive_window_minutes"] = minutes
        analysis["adaptive_confidence"] = confidence
        analysis["focused_event_count"] = len(logs)
        analysis["focused_logs"] = logs

        if confidence > best_confidence:
            best_confidence = confidence
            best_result = analysis

        if confidence >= _CONFIDENCE_THRESHOLD:
            break

    return best_result or {"adaptive_window_minutes": _EXPANSION_STEPS[-1], "adaptive_confidence": 0.0}


# =========================================================
# ROOT CAUSE BOOSTING
# =========================================================
def boost_root_cause_candidates(
    ranked_services: list[dict],
    focus_service: str,
) -> list[dict]:
    upstream = set(_get_incoming(focus_service))
    signal_boosts = get_boost_overrides()
    upstream_boost = get_fusion_config("upstream_boost", 0.25)
    boosted = []
    for item in ranked_services:
        score = item["score"]
        if item["service"] in upstream:
            score += upstream_boost
        for signal, boost in signal_boosts.items():
            if signal in item["signals"]:
                score += boost
        boosted.append({**item, "boosted_score": round(score, 3)})
    return sorted(boosted, key=lambda x: x["boosted_score"], reverse=True)


def boost_with_trace_correlation(
    ranked_services: list[dict],
    trace_rankings: list[dict],
) -> list[dict]:
    """Apply an additional score boost from distributed trace root-cause signals."""
    trace_root_scores: dict[str, int] = {}
    for item in trace_rankings:
        root = item["analysis"].get("root_cause")
        if root:
            svc = root["service"]
            trace_root_scores[svc] = max(trace_root_scores.get(svc, 0), root["score"])

    boosted = []
    for item in ranked_services:
        score = item["boosted_score"]
        if item["service"] in trace_root_scores:
            score += trace_root_scores[item["service"]] / 100
        boosted.append({**item, "trace_boosted_score": round(score, 3)})
    return sorted(boosted, key=lambda x: x["trace_boosted_score"], reverse=True)


# =========================================================
# MAIN INVESTIGATION
# =========================================================

def extract_trace_start_time(trace_id: str) -> str | None:
    """Resolve trace and return earliest span start_time as ISO string, or None."""
    if not trace_id:
        return None
    try:
        from src.integrations.gcp.gcp_traces import get_trace_details
        result = get_trace_details(trace_id)
        times = [s["start_time"] for s in result.get("spans", []) if s.get("start_time")]
        return sorted(times)[0] if times else None
    except Exception:
        return None


def investigate_incident_t0(
    service_name: str,
    minutes: int = 30,
    projects: list[str] | None = None,
    incident_time: str = "",
    trace_id: str = "",
    incident_end_time: str = "",
    namespace: str = "",
    service_aliases: list[str] | None = None,
    session_id: str = "",
    log_cache: dict | None = None,
    _investigation_id: str = "",
) -> dict:
    _inv_logger.info(f"[T0_DEBUG] investigate_incident_t0 ENTERED service={service_name} log_cache_keys={list((log_cache or {}).keys())}")
    _inv_logger.info(f"[T0_DEBUG] investigate_incident_t0 ENTERED service={service_name} log_cache_keys={list((log_cache or {}).keys())}")
    projects = projects or GCP_PROJECTS
    if not projects:
        return {"success": False, "reason": "No GCP projects configured."}

    resolved_namespace = namespace or DEFAULT_NAMESPACE or ""
    # Use all aliases for broad signal fetch — never just service_name alone
    services_to_query = service_aliases if service_aliases else build_service_scope(service_name)

    # Anchor priority: explicit incident_time → trace start time → now
    if incident_time:
        try:
            anchor = datetime.fromisoformat(incident_time.replace("Z", "+00:00"))
            if anchor.tzinfo is None:
                anchor = anchor.replace(tzinfo=timezone.utc)
        except ValueError:
            anchor = _now()
    elif trace_id:
        trace_time = extract_trace_start_time(trace_id)
        try:
            anchor = datetime.fromisoformat(trace_time.replace("Z", "+00:00")) if trace_time else _now()
            if anchor.tzinfo is None:
                anchor = anchor.replace(tzinfo=timezone.utc)
        except (ValueError, AttributeError):
            anchor = _now()
    else:
        anchor = _now()

    # Use explicit end time if provided (from IncidentWindow), otherwise anchor + minutes
    if incident_end_time:
        try:
            end_dt = datetime.fromisoformat(incident_end_time.replace("Z", "+00:00"))
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=timezone.utc)
            end = end_dt
        except ValueError:
            end = anchor + timedelta(minutes=minutes)
        # anchor is already investigation_start (lookback applied) — use it directly
        start = anchor
    else:
        end = anchor + timedelta(minutes=minutes)
        start = anchor - timedelta(minutes=minutes)
    services = build_service_scope(service_name)
    # Merge scope with explicit aliases — aliases take priority for log queries
    all_query_services = list(dict.fromkeys(services_to_query + services))
    t0_log = T0Logger(service_name, _iso(anchor), session_id=session_id)
    t0_log.step("scope_expanded", services=all_query_services, window_start=_iso(start), window_end=_iso(end))

    # auto-calculate thresholds for any service that doesn't have a config file yet
    from src.incidents.threshold_calculator import ensure_service_thresholds
    for svc in services:
        ensure_service_thresholds(svc)
    t0_log.step("thresholds_calibrated", services=services)

    broad_events = []
    # Use BigQuery log_cache if available (from log_prefetch_node)
    _inv_logger.info(f"[T0_DEBUG] log_cache check: source={log_cache.get('source') if log_cache else None} entries={len(log_cache.get('entries', [])) if log_cache else 0}")
    _inv_logger.info(f"[T0_DEBUG] log_cache check: source={log_cache.get('source') if log_cache else None} entries={len(log_cache.get('entries', [])) if log_cache else 0}")
    try:
        if log_cache and log_cache.get("source") == "bigquery" and log_cache.get("entries"):
            from src.integrations.gcp.log_cache_reader import get_all_cached_entries
            # Pass ALL severities to T0 — .NET apps log errors at INFO level
            # (MassTransit consumer disconnects, EF Core errors, etc.)
            # Cap at 500 entries to avoid LLM overload (spread across the time window)
            all_entries = get_all_cached_entries(log_cache, min_severity="")
            _inv_logger.info(f"[T0_DEBUG] all_entries from cache: {len(all_entries) if all_entries else 0}")
            _inv_logger.info(f"[T0_DEBUG] all_entries from cache: {len(all_entries) if all_entries else 0}")
            
            if all_entries and len(all_entries) > 1000:
                # Stratified sampling strategy:
                # 1. ALL WARNING/ERROR/CRITICAL/ALERT/EMERGENCY → ALWAYS kept (no cap)
                #    These are the spike signals. Dropping any of them risks missing
                #    a subtle per-service spike (e.g., 5 errors from a quiet component).
                # 2. INFO/DEBUG/DEFAULT → capped at _INFO_BUDGET (sampled evenly)
                #    These provide temporal context (baseline normal traffic) but are
                #    mostly noise (health checks, gRPC OK, routine logs).
                _INFO_BUDGET = 1000
                _HIGH_SEVERITIES = {"WARNING", "ERROR", "CRITICAL", "ALERT", "EMERGENCY"}
                high_sev = [e for e in all_entries if (e.get("severity") or "").upper() in _HIGH_SEVERITIES]
                low_sev = [e for e in all_entries if (e.get("severity") or "").upper() not in _HIGH_SEVERITIES]
                
                # ALL high-severity kept unconditionally — never sample errors
                # Only cap INFO to provide baseline context without overwhelming the pipeline
                if low_sev and len(low_sev) > _INFO_BUDGET:
                    step = max(1, len(low_sev) // _INFO_BUDGET)
                    info_sample = low_sev[::step][:_INFO_BUDGET]
                else:
                    info_sample = low_sev
                
                # Merge and sort by timestamp to preserve temporal order
                cached_entries = high_sev + info_sample
                cached_entries.sort(key=lambda e: e.get("timestamp", ""))
                
                _inv_logger.info(
                    f"[T0_DEBUG] stratified_sample: high_sev={len(high_sev)} (ALL kept) "
                    f"low_sev={len(low_sev)} info_sampled={len(info_sample)} "
                    f"final={len(cached_entries)}"
                )
            else:
                cached_entries = all_entries
            
            if cached_entries:
                # Convert BQ cache entries to the format expected by T0 detector
                all_query_lower = {t.lower() for t in all_query_services}
                for entry in cached_entries:
                    if not entry or not isinstance(entry, dict):
                        continue
                    labels = (entry.get("resource") or {}).get("labels") or {}
                    container = labels.get("container_name", "")
                    # Filter to only our target services
                    if container and container.lower() in all_query_lower:
                        message = entry.get("textPayload", "") or ""
                        if not message:
                            jp = entry.get("jsonPayload")
                            if isinstance(jp, dict):
                                message = jp.get("message", "") or str(jp)[:500]
                            elif jp:
                                message = str(jp)[:500]
                        broad_events.append({
                            "timestamp": entry.get("timestamp", ""),
                            "service": container,
                            "severity": entry.get("severity", "INFO"),
                            "message": message,
                            "source": "bigquery_cache",
                        })
                logger.info(
                    f"[t0] using log_cache: {len(all_entries)} total, "
                    f"{len(cached_entries)} sampled, "
                    f"{len(broad_events)} matched target services"
                )
                _inv_logger.info(f"[T0_DEBUG] log_cache SUCCESS: all={len(all_entries)} sampled={len(cached_entries)} matched={len(broad_events)}")
    except Exception as e:
        import traceback
        _inv_logger.warning(f"[T0_DEBUG] log_cache EXCEPTION: {e}\n{traceback.format_exc()}")
        logger.warning(f"[t0] log_cache read failed, falling back to Cloud Logging API: {e}\n{traceback.format_exc()}")
        broad_events = []

    # Fallback to Cloud Logging API if cache is empty or unavailable
    if not broad_events:
        _inv_logger.info(f"[T0_DEBUG] FALLBACK to Cloud Logging API (broad_events={len(broad_events)})")
        broad_events = fetch_broad_signals(
            services=all_query_services,
            start_time=_iso(start),
            end_time=_iso(end),
            projects=projects,
            namespace=resolved_namespace,
        )

    metric_events = fetch_metric_range_events_for_services(
        services=all_query_services,
        namespace=resolved_namespace,
        start_time=_iso(start),
        end_time=_iso(end),
        step="30s",
        incident_time=incident_time,
    )
    all_broad_events = broad_events + metric_events
    all_broad_events = deduplicate_evidence(all_broad_events)
    t0_log.step("broad_signals_fetched", log_events=len(broad_events), metric_events=len(metric_events), total=len(all_broad_events))

    # Trace: metrics data
    try:
        from src.observability.investigation_trace import get_trace as _get_inv_trace
        _itrace = _get_inv_trace({"investigation_id": _investigation_id or session_id or service_name})
        if metric_events:
            _itrace.section("T0: METRICS DATA (Prometheus)", data={
                "Metrics events fetched": len(metric_events),
                "Services queried": all_query_services,
                "Time range": f"{_iso(start)} → {_iso(end)}",
                "Step": "30s",
                "Metric events detail": [
                    {"ts": e.get("timestamp", "")[:19], "service": e.get("service", ""),
                     "signal": e.get("signal_type", ""), "metric": e.get("metric_name", ""),
                     "value": e.get("value", ""), "msg": e.get("message", "")[:120]}
                    for e in metric_events[:20]
                ],
            })
        else:
            _itrace.section("T0: METRICS DATA (Prometheus)", data={
                "Status": "No metric anomalies detected",
                "Services queried": all_query_services,
                "Time range": f"{_iso(start)} → {_iso(end)}",
            })
    except Exception:
        pass

    # Log per-service event breakdown from raw events (pre-LLM classification)
    from collections import Counter
    svc_counts = Counter(e.get("service", "unknown") for e in all_broad_events)
    t0_log.detail("broad_signals_breakdown",
        note="signal_type shown here is pre-LLM (error/warning/unknown from severity only). Final signals after LLM are in t0_detected.",
        per_service=dict(svc_counts.most_common()),
        severity_counts=dict(Counter(e.get("severity", "?") for e in all_broad_events).most_common()),
        sample_messages=[
            {"ts": e.get("timestamp", "")[:19], "svc": e.get("service", ""),
             "severity": e.get("severity", ""), "msg": e.get("message", "")[:120]}
            for e in all_broad_events[:10]
        ],
    )

    # Debug: dump raw T0 broad signals to file
    _dump_t0_raw_logs(service_name, all_broad_events, session_id=session_id)

    # Build service criticality profile for T0 scoring
    service_profile = None
    try:
        from src.graph.intelligence.service_criticality import build_service_profile
        _profile_state = {
            "code_findings": {},
            "k8s_findings": {},
            "raw_gcp_evidence": {"error_logs": " ".join(e.get("message", "") for e in broad_events[:50])},
        }
        service_profile = build_service_profile(service_name, _profile_state)
        t0_log.detail("service_criticality_profile",
            role=service_profile.get("role") if service_profile else None,
            dependencies=service_profile.get("critical_dependencies", {}) if service_profile else {},
            deps_used=service_profile.get("deps_used", []) if service_profile else [],
        )
    except Exception as e:
        t0_log.detail("service_criticality_profile", error=str(e))

    t0_result = analyze_t0(all_broad_events, service_profile=service_profile, session_id=session_id, _investigation_id=_investigation_id)

    # Log post-LLM signal breakdown from buckets (these reflect actual classified signals)
    from collections import Counter
    post_llm_signals: Counter = Counter()
    post_llm_services: Counter = Counter()
    for bucket in t0_result.get("buckets", []):
        for sig, cnt in bucket.get("signal_counts", {}).items():
            post_llm_signals[sig] += cnt
        for svc, cnt in bucket.get("service_counts", {}).items():
            post_llm_services[svc] += cnt
    t0_log.detail("post_llm_signal_breakdown",
        per_signal=dict(post_llm_signals.most_common()),
        per_service=dict(post_llm_services.most_common()),
    )

    t0_log.step("t0_detected",
        t0=t0_result.get("t0"),
        first_abnormal_service=t0_result.get("first_abnormal_service"),
        first_abnormal_signal=t0_result.get("first_abnormal_signal"),
        confidence=t0_result.get("confidence"),
        buckets=len(t0_result.get("buckets", [])),
    )

    # Log full T0 bucket detail — top buckets by event count
    buckets = t0_result.get("buckets", [])
    non_empty = [b for b in buckets if b.get("total_events", 0) > 0]
    t0_log.detail("t0_buckets",
        total_buckets=len(buckets),
        non_empty_buckets=len(non_empty),
        top_buckets=[
            {"bucket_start": b["bucket_start"], "total_events": b["total_events"],
             "services": b.get("service_counts", {}), "signals": b.get("signal_counts", {})}
            for b in sorted(non_empty, key=lambda x: x["total_events"], reverse=True)[:10]
        ],
    )

    # Log ranked services from broad T0
    t0_log.detail("t0_ranked_services",
        candidates=[
            {"service": r["service"], "score": r["score"],
             "signals": r["signals"], "first_seen": r.get("first_seen", "")}
            for r in t0_result.get("ranked_services", [])[:10]
        ],
    )

    # Log precursor events from broad T0
    t0_log.detail("t0_precursor_events",
        count=len(t0_result.get("precursor_events", [])),
        events=[
            {"ts": e["timestamp"][:19], "service": e["service"],
             "signal": e["signal_type"], "severity": e["severity"],
             "msg": e["message"][:150]}
            for e in t0_result.get("precursor_events", [])[:20]
        ],
    )

    # Log temporal precursor chain
    chain = t0_result.get("temporal_precursor_chain", [])
    t0_log.detail("t0_precursor_chain",
        count=len(chain),
        chain=[
            {"ts": c["timestamp"][:19], "service": c["service"],
             "signal": c["signal_type"], "score": c["precursor_score"],
             "seconds_before_t0": c["seconds_before_t0"],
             "global_weight": c["global_weight"], "dep_mult": c["service_multiplier"]}
            for c in chain[:20]
        ],
    )

    if not t0_result["t0"]:
        t0_log.done(success=False, reason="No T0 detected in broad signal window.")
        # Trace: add scope/sampling sections even on failure
        try:
            from src.observability.investigation_trace import get_trace as _get_t
            _tr = _get_t({"investigation_id": _investigation_id or session_id or service_name})
            from collections import Counter as _C
            _svc_c = _C(e.get("service", "unknown") for e in broad_events)
            _sev_c = _C(e.get("severity", "?") for e in broad_events)
            _tr.section("T0: SCOPE & WINDOW", data={
                "Service": service_name, "Namespace": resolved_namespace,
                "Window start": _iso(start), "Window end": _iso(end),
                "Window duration": f"{int((end - start).total_seconds() / 60)} min",
                "Services in scope": all_query_services,
            })
            _tr.section("T0: LOG FETCH & SAMPLING", data={
                "Source": "BigQuery cache" if (log_cache and log_cache.get("source") == "bigquery") else "Cloud Logging API",
                "Raw from BQ": log_cache.get("total_entries", 0) if log_cache else 0,
                "After sampling": len(broad_events),
                "Metric events": len(metric_events),
                "Total to detector": len(all_broad_events),
                "Per-service": dict(_svc_c.most_common()),
                "Per-severity": dict(_sev_c.most_common()),
            })
            _tr.section("T0: RESULT — FAILED", data={
                "Reason": "No T0 detected in broad signal window",
                "Broad events analyzed": len(all_broad_events),
                "Buckets scanned": len(t0_result.get("buckets", [])),
                "Ranked services": [
                    {"service": r["service"], "score": round(r["score"], 3), "signals": r["signals"]}
                    for r in t0_result.get("ranked_services", [])[:5]
                ],
            })
        except Exception:
            pass
        return {
            "success": False,
            "reason": "No T0 detected in broad signal window.",
            "service_scope": services,
            "broad_event_count": len(all_broad_events),
            "metric_event_count": len(metric_events),
        }

    focused_result = adaptive_window_investigation(
        services=services,
        t0=t0_result["t0"],
        projects=projects,
        t0_log=t0_log,
        all_services=all_query_services,
        namespace=resolved_namespace,
    )
    t0_log.step("adaptive_window_done",
        window_minutes=focused_result.get("adaptive_window_minutes"),
        adaptive_confidence=focused_result.get("adaptive_confidence"),
        focused_events=focused_result.get("focused_event_count"),
        precursor_events=len(focused_result.get("precursor_events", [])),
        t0=focused_result.get("t0"),
        first_service=focused_result.get("first_abnormal_service"),
        first_signal=focused_result.get("first_abnormal_signal"),
    )

    focused_logs = focused_result.pop("focused_logs", [])
    _t0_windows = focused_result.get("focused_windows") or {}
    _wide = _t0_windows.get("wide", {})
    _focused_start = _wide.get("start") or _iso(start)
    _focused_end   = _wide.get("end")   or _iso(end)

    t0_log.detail("focused_windows",
        windows=_t0_windows,
        using_start=_focused_start,
        using_end=_focused_end,
    )

    focused_metric_events = fetch_metric_range_events_for_services(
        services=services,
        namespace=resolved_namespace,
        start_time=_focused_start,
        end_time=_focused_end,
        step="30s",
        incident_time=incident_time,
    )

    if focused_metric_events:
        from collections import Counter
        met_sig = Counter(e.get("signal_type", "unknown") for e in focused_metric_events)
        t0_log.detail("focused_metric_events",
            count=len(focused_metric_events),
            per_signal=dict(met_sig.most_common()),
            events=[
                {"ts": e.get("timestamp", "")[:19], "service": e.get("service", ""),
                 "signal": e.get("signal_type", ""), "msg": e.get("message", "")[:120]}
                for e in focused_metric_events[:10]
            ],
        )
    else:
        t0_log.detail("focused_metric_events", count=0, reason="no metric anomalies detected in focused window")
    all_focused = focused_logs + focused_metric_events
    trace_events = extract_trace_events(all_focused)
    grouped_traces = group_by_trace_id(trace_events)
    trace_rankings = rank_traces(grouped_traces)
    t0_log.step("trace_correlation_done",
        trace_events=len(trace_events),
        grouped_traces=len(grouped_traces),
        trace_rankings=len(trace_rankings),
    )
    t0_log.detail("trace_rankings_detail",
        rankings=[
            {"trace_id": r.get("trace_id", "")[:16],
             "root_service": ((r.get("analysis") or {}).get("root_cause") or {}).get("service", ""),
             "root_score": ((r.get("analysis") or {}).get("root_cause") or {}).get("score"),
             "span_count": r.get("span_count", 0),
             "failed_services": (r.get("analysis") or {}).get("failed_services", [])}
            for r in trace_rankings[:5]
        ],
    )

    upstream_services = set(_get_incoming(service_name))
    t0_log.detail("boost_inputs",
        focused_ranked_services=[
            {"service": r["service"], "score": r["score"], "signals": r["signals"]}
            for r in focused_result.get("ranked_services", [])[:10]
        ],
        upstream_services=list(upstream_services),
        note="upstream services get +0.25 boost",
    )

    boosted = boost_root_cause_candidates(
        ranked_services=focused_result.get("ranked_services", []),
        focus_service=service_name,
    )
    boosted = boost_with_trace_correlation(
        ranked_services=boosted,
        trace_rankings=trace_rankings,
    )

    t0_log.detail("boosted_candidates",
        candidates=[
            {"service": b["service"],
             "original_score": b.get("score"),
             "boosted_score": b.get("boosted_score"),
             "trace_boosted_score": b.get("trace_boosted_score"),
             "signals": b["signals"],
             "first_seen": b.get("first_seen", "")}
            for b in boosted[:10]
        ],
    )

    t0_log.detail("precursor_confidence_scoring",
        precursor_count=len(focused_result.get("precursor_events", [])),
        score_breakdown=[
            {"service": e.get("service"), "signal": e.get("signal_type"),
             "weight": _PRECURSOR_SIGNAL_WEIGHTS.get(e.get("signal_type", "unknown"), 0.10)}
            for e in focused_result.get("precursor_events", [])[:10]
        ],
        final_confidence=focused_result.get("adaptive_confidence"),
        confidence_threshold=_CONFIDENCE_THRESHOLD,
    )

    deployment_correlations = correlate_incident_with_deployments(
        impacted_services=services,
        incident_time=incident_time,
    )
    historical_matches = search_incident_memory(
        impacted_services=services,
        symptoms=[],
    )
    fused_results = fuse_evidence(
        ranked_services=focused_result.get("ranked_services", []),
        trace_rankings=trace_rankings,
        deployment_correlations=deployment_correlations,
        historical_matches=historical_matches,
        dependency_focus_service=service_name,
    )

    probable = fused_results[0] if fused_results else None
    t0_log.step("evidence_fusion_done",
        fused_results=len(fused_results),
        probable_root_cause=probable.get("service") if probable else None,
        final_confidence=probable.get("final_confidence") if probable else None,
        deployment_correlations=len(deployment_correlations),
        historical_matches=len(historical_matches),
    )

    t0_log.detail("fused_evidence",
        results=[
            {"service": r.get("service"), "final_confidence": r.get("final_confidence"),
             "sources": r.get("sources", []), "signals": r.get("signals", []),
             "reasons": r.get("reasons", [])[:3]}
            for r in fused_results[:5]
        ],
        deployment_correlations=[
            {"service": d.get("service"), "mr": d.get("mr_title", "")[:80],
             "merged_at": d.get("merged_at", "")}
            for d in deployment_correlations[:5]
        ] if deployment_correlations else [],
        historical_matches=[
            {"id": h.get("incident_id", "")[:12], "score": h.get("score"),
             "service": h.get("service", ""), "root": h.get("root_cause", "")[:80]}
            for h in historical_matches[:3]
        ] if historical_matches else [],
    )
    t0_log.done(success=True)

    # ── Comprehensive investigation trace (human-readable) ──────────────────
    try:
        from src.observability.investigation_trace import get_trace
        # Use the graph-level investigation_id to find the existing trace
        _trace_state = {"investigation_id": _investigation_id or session_id or service_name}
        trace = get_trace(_trace_state)

        from collections import Counter as _Ctr

        # Scope section
        trace.section("T0: SCOPE & WINDOW", data={
            "Service": service_name,
            "Namespace": resolved_namespace,
            "Anchor": _iso(anchor),
            "Window start": _iso(start),
            "Window end": _iso(end),
            "Window duration": f"{int((end - start).total_seconds() / 60)} minutes",
            "Services in scope": all_query_services,
            "Dependency scope": services,
        })

        # Sampling section
        _svc_counts = _Ctr(e.get("service", "unknown") for e in broad_events)
        _sev_counts = _Ctr(e.get("severity", "?") for e in broad_events)
        trace.section("T0: LOG FETCH & SAMPLING", data={
            "Source": "BigQuery cache" if (log_cache and log_cache.get("source") == "bigquery") else "Cloud Logging API",
            "Raw log entries from BQ": log_cache.get("total_entries", 0) if log_cache else 0,
            "After stratified sampling": len(broad_events),
            "Metric events added": len(metric_events),
            "Total to T0 detector": len(all_broad_events),
            "Per-service breakdown": dict(_svc_counts.most_common()),
            "Severity breakdown": dict(_sev_counts.most_common()),
            "Sample messages": [
                {"ts": e.get("timestamp", "")[:19], "svc": e.get("service", ""),
                 "severity": e.get("severity", ""), "msg": e.get("message", "")[:100]}
                for e in all_broad_events[:5]
            ],
        })

        # Signal classification (post-LLM)
        trace.section("T0: SIGNAL CLASSIFICATION (post-LLM)", data={
            "Per signal": dict(post_llm_signals.most_common()),
            "Per service": dict(post_llm_services.most_common()),
            "Total classified": sum(post_llm_signals.values()),
        })

        # Spike detection / T0 result
        _spike_bucket = None
        for b in t0_result.get("buckets", []):
            if b.get("bucket_start") and b.get("total_events", 0) > 100:
                _spike_bucket = b
                break
        trace.section("T0: SPIKE DETECTION", data={
            "T0 detected": t0_result.get("t0", "(none)"),
            "First abnormal service": t0_result.get("first_abnormal_service", ""),
            "First abnormal signal": t0_result.get("first_abnormal_signal", ""),
            "Confidence": t0_result.get("confidence", 0),
            "Total buckets": len(t0_result.get("buckets", [])),
            "Non-empty buckets": len(non_empty),
            "Spike bucket": {
                "time": _spike_bucket.get("bucket_start", ""),
                "total_events": _spike_bucket.get("total_events", 0),
                "services": _spike_bucket.get("service_counts", {}),
                "signals": _spike_bucket.get("signal_counts", {}),
            } if _spike_bucket else "(no spike bucket > 100 events)",
            "Ranked services": [
                {"service": r["service"], "score": round(r["score"], 3),
                 "signals": r["signals"], "first_seen": r.get("first_seen", "")}
                for r in t0_result.get("ranked_services", [])[:5]
            ],
        })

        # Precursor chain
        _chain = t0_result.get("temporal_precursor_chain", [])
        if _chain:
            trace.section("T0: PRECURSOR CHAIN", data={
                "Count": len(_chain),
                "Chain": [
                    {"ts": c["timestamp"][:19], "service": c["service"],
                     "signal": c["signal_type"], "score": round(c["precursor_score"], 3),
                     "seconds_before_t0": c["seconds_before_t0"]}
                    for c in _chain[:15]
                ],
            })

        # Adaptive window
        # Data from t0_log details already captured — extract from focused_result
        trace.section("T0: ADAPTIVE WINDOW", data={
            "Best window": f"{focused_result.get('adaptive_window_minutes', '?')} min",
            "Best confidence": focused_result.get("adaptive_confidence", 0),
            "Confidence threshold": _CONFIDENCE_THRESHOLD,
            "Focused events": focused_result.get("focused_event_count", 0),
            "Precursor events": len(focused_result.get("precursor_events", [])),
            "T0 (focused)": focused_result.get("t0", ""),
            "First service (focused)": focused_result.get("first_abnormal_service", ""),
            "Ranked services (focused)": [
                {"service": r["service"], "score": round(r["score"], 3), "signals": r["signals"]}
                for r in focused_result.get("ranked_services", [])[:5]
            ],
        })

        # Trace correlation
        trace.section("T0: TRACE CORRELATION", data={
            "Trace events extracted": len(trace_events),
            "Grouped traces": len(grouped_traces),
            "Trace rankings": len(trace_rankings),
            "Top traces": [
                {"trace_id": r.get("trace_id", "")[:16],
                 "root_service": r.get("analysis", {}).get("root_cause", {}).get("service", ""),
                 "root_score": r.get("analysis", {}).get("root_cause", {}).get("score", 0)}
                for r in trace_rankings[:5]
            ],
        })

        # Boosted candidates
        trace.section("T0: ROOT CAUSE BOOSTING", data={
            "Upstream services": list(upstream_services),
            "Boosted candidates": [
                {"service": b["service"],
                 "original": round(b.get("score", 0), 3),
                 "boosted": round(b.get("boosted_score", 0), 3),
                 "trace_boosted": round(b.get("trace_boosted_score", 0), 3),
                 "signals": b["signals"]}
                for b in boosted[:5]
            ],
        })

        # Evidence fusion
        trace.section("T0: EVIDENCE FUSION", data={
            "Fused results": len(fused_results),
            "Probable root cause": probable.get("service") if probable else "(none)",
            "Final confidence": probable.get("final_confidence") if probable else 0,
            "Sources": probable.get("sources", []) if probable else [],
            "Deployment correlations": len(deployment_correlations),
            "Historical matches": len(historical_matches),
            "Top fused": [
                {"service": r.get("service", ""), "confidence": r.get("final_confidence", 0),
                 "sources": r.get("sources", []), "signals": r.get("signals", [])}
                for r in fused_results[:3]
            ],
        })
    except Exception as _trace_err:
        logger.debug(f"[investigate_t0] trace hook failed: {_trace_err}")
    # ── End comprehensive trace ─────────────────────────────────────────────

    return {
        "success":               True,
        "service_scope":         services,
        "broad_event_count":     len(all_broad_events),
        "metric_event_count":    len(metric_events),
        "focused_event_count":   focused_result.get("focused_event_count", 0),
        "investigation_anchor":  _iso(anchor),
        "t0_analysis":           focused_result,
        "boosted_candidates":    boosted,
        "probable_root_cause":   fused_results[0] if fused_results else None,
        "trace_rankings":        trace_rankings,
        "trace_analysis":        format_trace_analysis(trace_events),
        "trace_mermaid":         generate_trace_mermaid(trace_events),
        "metric_events":         metric_events,
        "deployment_correlations": deployment_correlations,
        "historical_matches":    historical_matches,
        "fused_results":         fused_results,
        "fused_evidence_text":   format_fused_evidence(fused_results),
    }


# =========================================================
# FORMATTER
# =========================================================

def format_incident_investigation(
    service_name: str,
    minutes: int = 30,
    incident_time: str = "",
    trace_id: str = "",
) -> str:
    result = investigate_incident_t0(
        service_name=service_name,
        minutes=minutes,
        incident_time=incident_time,
        trace_id=trace_id,
    )
    lines = ["# Incident Investigation", ""]

    if not result["success"]:
        lines.append(result["reason"])
        return "\n".join(lines)

    lines += [
        f"Investigated service: {service_name}",
        f"Service scope: {', '.join(result['service_scope'])}",
        f"Investigation anchor: {result.get('investigation_anchor', 'now')}",
        f"Broad events analyzed: {result['broad_event_count']}",
        f"Metric signals analyzed: {result.get('metric_event_count', 0)}",
        f"Focused events analyzed: {result['focused_event_count']}",
        "",
    ]

    t0 = result["t0_analysis"]
    lines += [
        "## T0 Analysis",
        "",
        f"- T0: {t0['t0']}",
        f"- First abnormal service: {t0['first_abnormal_service']}",
        f"- First abnormal signal: {t0['first_abnormal_signal']}",
        f"- Confidence: {t0['confidence']}",
        f"- Adaptive window: {t0.get('adaptive_window_minutes')}m",
        f"- Adaptive confidence: {t0.get('adaptive_confidence')}",
        "",
    ]

    probable = result["probable_root_cause"]
    if probable:
        # fused result has final_confidence; boosted result has trace_boosted_score/boosted_score
        if "final_confidence" in probable:
            lines += [
                "## Unified Root Cause",
                "",
                f"- service={probable['service']}",
                f"- final_confidence={probable['final_confidence']}",
                f"- evidence_sources={', '.join(probable['sources'])}",
                f"- signals={', '.join(probable['signals']) or 'none'}",
                f"- reasoning={', '.join(probable['reasons'])}",
                "",
            ]
        else:
            score_key = "trace_boosted_score" if "trace_boosted_score" in probable else "boosted_score"
            lines += [
                "## Probable Root Cause",
                "",
                f"- service={probable['service']}",
                f"- score={probable[score_key]}",
                f"- first_seen={probable.get('first_seen')}",
                f"- signals={', '.join(probable.get('signals', []))}",
                "",
            ]

    lines += ["## Ranked Candidates", ""]
    for item in result["boosted_candidates"][:10]:
        score_key = "trace_boosted_score" if "trace_boosted_score" in item else "boosted_score"
        lines.append(
            f"- {item['service']} score={item[score_key]} "
            f"signals={', '.join(item['signals'])}"
        )

    lines += ["", "## Precursor Events", ""]
    for event in t0["precursor_events"][:15]:
        lines.append(
            f"- {event['timestamp']} {event['service']} "
            f"[{event['signal_type']}] {event['message']}"
        )

    chain = t0.get("temporal_precursor_chain", [])
    if chain:
        lines += ["", format_temporal_precursor_chain(chain)]

    if result.get("trace_analysis"):
        lines += ["", "## Distributed Trace Analysis", "", result["trace_analysis"]]

    if result.get("trace_mermaid"):
        lines += ["", "## Trace Dependency Graph", "", result["trace_mermaid"]]

    if result.get("fused_evidence_text"):
        lines += ["", "## Cross-Signal Evidence Fusion", "", result["fused_evidence_text"]]

    return "\n".join(lines)
