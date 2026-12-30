import json

from src.agents.gcp import synthesize_gcp_finding
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.core.config import GCP_PROJECTS
from src.core.service_context import get_namespace_for_service, upsert_service_context
from src.graph.utils.compact_context import compact_context
from src.graph.utils.node_tracking import already_completed, mark_completed
from src.graph.intelligence.evidence_planner import (
    build_evidence_plan, build_component_evidence_plan
)
from src.graph.intelligence.evidence_coverage import validate_evidence_coverage
from src.graph.intelligence.alias_validator import should_terminate_early
from src.integrations.gcp.gcp_logging import _query_logs
from src.integrations.metrics_provider import MetricsProvider
from src.state.incident_state import IncidentState

logger = get_logger()


def _dump_raw_logs(service: str, entries: list[dict], session_id: str = "") -> None:
    """Write raw GCP log entries to logs/gcp_raw/<session_id>.jsonl for debug."""
    if not entries:
        return
    try:
        from pathlib import Path
        from datetime import datetime, timezone
        out_dir = Path("logs/gcp_raw")
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        _sid = session_id.split(":")[-1] if session_id else ""
        fname = f"{_sid}_gcp.jsonl" if _sid else f"{service}_{ts}.jsonl"
        out_file = out_dir / fname
        with open(out_file, "w", encoding="utf-8") as f:
            for entry in entries:
                f.write(json.dumps(entry, default=str) + "\n")
        logger.info(f"[gcp_node] raw logs dumped: {out_file} ({len(entries)} entries)")
        from src.core.log_shipper import ship_and_delete
        ship_and_delete(out_file)
    except Exception as e:
        logger.warning(f"[gcp_node] raw log dump failed: {e}")


# ──────────────────────────────────────────────────────────────────────────────
# Exception Stack Trace Extraction (Gap #2 Fix)
# ──────────────────────────────────────────────────────────────────────────────
def _extract_exception_traces(entries: list[dict]) -> dict:
    """Extract and categorize .NET exceptions from GCP logs."""
    exceptions = {}
    for e in entries:
        if not isinstance(e, dict):
            continue
        payload = e.get("textPayload", "") or e.get("jsonPayload", {})
        if isinstance(payload, dict):
            payload = str(payload)
        payload_str = str(payload).lower()
        
        exc_type = None
        if "outofmemoryexception" in payload_str or "out of memory" in payload_str:
            exc_type = "OutOfMemoryException"
        elif "threadabortexception" in payload_str or "thread abort" in payload_str:
            exc_type = "ThreadAbortException"
        elif "serviceunavailableexception" in payload_str:
            exc_type = "ServiceUnavailableException"
        elif "exception" in payload_str and ("rabbitmq" in payload_str or "consumer" in payload_str):
            exc_type = "RabbitMQ.Client.Exceptions"
        
        if exc_type:
            if exc_type not in exceptions:
                exceptions[exc_type] = []
            exceptions[exc_type].append({
                "timestamp": e.get("timestamp", ""),
                "severity": e.get("severity", ""),
                "trace": str(payload)[:500],
                "labels": e.get("labels", {}),
            })
    return exceptions


# ──────────────────────────────────────────────────────────────────────────────
# Event Correlation Timeline (Gap #3 Fix) - GENERIC (NO HARDCODED KEYWORDS)
# ──────────────────────────────────────────────────────────────────────────────
def _correlate_event_batch_to_spike(entries: list[dict], metrics_dict: dict) -> dict:
    """Detect log volume spike and correlate to resource spike (service-agnostic).
    
    NO HARDCODED KEYWORDS. Works for any service, any event type.
    Algorithm: Find 60s window with 3+ logs, correlate to metric spike.
    """
    from datetime import datetime
    
    if not entries or not metrics_dict:
        return {"correlation": "UNABLE_TO_CORRELATE"}
    
    # Extract all log timestamps (no keyword filtering)
    log_timestamps = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        ts_str = e.get("timestamp", "")
        if ts_str:
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                log_timestamps.append(ts.timestamp())
            except Exception:
                pass
    
    if not log_timestamps:
        return {"correlation": "UNABLE_TO_CORRELATE"}
    
    # Detect log volume spike: 3+ logs in 60-second window
    log_timestamps.sort()
    log_volume_spike = None
    
    for i in range(len(log_timestamps) - 2):
        window_start = log_timestamps[i]
        window_end = window_start + 60
        count_in_window = sum(1 for ts in log_timestamps if window_start <= ts <= window_end)
        if count_in_window >= 3:
            log_volume_spike = window_start
            break
    
    if not log_volume_spike:
        return {"correlation": "UNABLE_TO_CORRELATE"}
    
    # Find resource metric spike (max > 1.5x average)
    spike_times = []
    for m_name, m_data in (metrics_dict or {}).items():
        if isinstance(m_data, dict) and "summary" in m_data:
            summary = m_data["summary"]
            if summary and summary.get("max", 0) > (summary.get("avg", 0) or 1) * 1.5:
                spike_times.append(m_name)
    
    if not spike_times:
        return {"correlation": "UNABLE_TO_CORRELATE"}
    
    # Correlate log volume spike to first metric spike
    try:
        dp_list = metrics_dict.get(spike_times[0], {}).get("datapoints", [])
        if dp_list and isinstance(dp_list, list) and len(dp_list) > 0:
            spike_ts_str = dp_list[0].get("timestamp", "")
            spike_ts = datetime.fromisoformat(spike_ts_str.replace("Z", "+00:00"))
            delay_sec = int(abs(spike_ts.timestamp() - log_volume_spike))
            correlation = "STRONG" if delay_sec < 120 else ("WEAK" if delay_sec < 600 else "NONE")
            
            log_volume_time = datetime.fromtimestamp(log_volume_spike).isoformat() + "Z"
            logs_in_window = sum(1 for ts in log_timestamps if log_volume_spike <= ts <= log_volume_spike + 60)
            
            return {
                "event_volume_spike_time": log_volume_time,
                "logs_in_spike_window": logs_in_window,
                "spike_metric": spike_times[0],
                "delay_seconds": delay_sec,
                "correlation": correlation,
            }
    except Exception as e:
        logger.debug(f"[event_correlation] failed: {e}")
    
    return {"correlation": "UNABLE_TO_CORRELATE"}


@safe_node("gcp", fallback={"gcp_findings": {}, "raw_gcp_evidence": {}})
def gcp_node(state: IncidentState) -> dict:
    if already_completed(state, "gcp"):
        return {}

    parsed = state.get("parsed_input", {})
    gcp_names = parsed.get("gcp_names", []) or []
    k8s_names = [parsed.get("k8s_name", "")] if parsed.get("k8s_name") else []
    service = parsed.get("service_name") or state.get("resolved_k8s_name") or (gcp_names[0] if gcp_names else "unknown")
    project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    namespace = get_namespace_for_service(state, service)
    logger.info(f"[namespace] using={namespace or '(not resolved)'}")
    trace_ids = parsed.get("trace_id", [])

    component_resolution = state.get("component_resolution") or {}
    resolved_components = component_resolution.get("components") or []
    query_targets = (
        component_resolution.get("query_names")
        or [service]
    )
    for n in gcp_names + k8s_names:
        if n and n not in query_targets:
            query_targets.insert(0, n)

    if resolved_components and component_resolution.get("source") != "fallback":
        evidence_plan = build_component_evidence_plan(
            components=resolved_components,
            criticality_profile=state.get("service_criticality_profile"),
            symptoms=parsed.get("symptoms", []),
            existing_findings=state.get("gcp_findings") or {},
        )
    else:
        evidence_plan = build_evidence_plan(
            service_name=service,
            gcp_names=gcp_names,
            k8s_names=k8s_names,
            symptoms=parsed.get("symptoms", []),
            existing_findings=state.get("gcp_findings") or {},
            criticality_profile=state.get("service_criticality_profile"),
            resolved_aliases=query_targets,
        )
    executed_queries: list[dict] = []

    upsert_service_context(state, service_name=service, namespace=namespace, source="gcp_node", confidence=0.80)

    incident_window = state.get("incident_window")
    if incident_window:
        log_start = incident_window.gcp_start()
        log_end = incident_window.gcp_end()
        use_window = True
    else:
        time_range = parsed.get("time_range", "30m")
        incident_time = parsed.get("incident_time", "")
        use_window = False

    evidence = {}

    # ──────────────────────────────────────────────────────────
    # Launch metrics fetch in parallel with log queries (no dependency on logs)
    # ──────────────────────────────────────────────────────────
    import concurrent.futures
    metrics_service = service
    if resolved_components:
        api_comp = next(
            (c for c in resolved_components if c.get("type") == "api"),
            resolved_components[0],
        )
        metrics_service = api_comp.get("name", service)
        logger.info(f"[gcp_node] metrics_service={metrics_service} type={api_comp.get('type')}")

    _metrics_executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)

    def _fetch_metrics_parallel() -> dict:
        """Fetch structured metrics — runs concurrently with log queries."""
        try:
            _mp = MetricsProvider(service=metrics_service, namespace=namespace, project_id=project_id)
            _ms = ""
            _me = ""
            if use_window:
                _ms, _me = log_start, log_end
            elif incident_time:
                from src.utils.time_window import resolve_time_window
                _ms, _me = resolve_time_window(incident_time, time_range)
            if _ms and _me:
                return _mp.get_structured_metrics(start_time=_ms, end_time=_me)
            else:
                return _mp.get_structured_metrics()
        except Exception as e:
            logger.warning(f"[gcp_node] parallel metrics fetch failed: {e}")
            return {"source": "degraded", "error": str(e)}

    _metrics_future = _metrics_executor.submit(_fetch_metrics_parallel)

    # ──────────────────────────────────────────────────────────
    # Error Logs (GCP Cloud Logging) — batched via TemporalQueryEngine
    # ──────────────────────────────────────────────────────────
    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from src.core.temporal_query_engine import run_batched_query
        from src.incidents.gcp_incident_investigator import _service_filter, _gcp_time_filter
        from src.integrations.gcp.gcp_logging import _format_entries

        _comp_type_map = {
            c.get("name", ""): c.get("type", "unknown")
            for c in resolved_components
        }
        _WORKER_TYPES = {"worker_compute", "worker", "batch", "scheduler", "unknown"}

        def _severity_for_alias(alias: str) -> str:
            comp_type = _comp_type_map.get(alias, "unknown")
            if comp_type in _WORKER_TYPES:
                return "WARNING"
            for req in evidence_plan:
                if alias in req.aliases and req.severity_floor == "WARNING" and req.priority == "high":
                    return "WARNING"
            return "ERROR"

        def _make_log_chunk_fn(alias: str, sev: str):
            def _fn(chunk_start: str, chunk_end: str, ctx: dict) -> dict:
                pid = ctx["project_id"]
                time_filter = _gcp_time_filter(chunk_start, chunk_end)
                svc_filter = f" AND {_service_filter(alias, namespace)}" if alias else ""
                log_filter = f"{time_filter} AND severity>={sev}{svc_filter}"
                entries = _query_logs(pid, log_filter, limit=50)
                if entries and "error" in entries[0]:
                    return {"status": "error", "error": entries[0]["error"]}
                return {"status": "success", "items": entries}
            return _fn

        all_raw_entries: list[dict] = []
        win_start = log_start if use_window else None
        win_end = log_end if use_window else None

        if not use_window and incident_time:
            from src.utils.time_window import resolve_time_window
            win_start, win_end = resolve_time_window(incident_time, time_range)

        # ── Try BQ cache first (populated by log_prefetch_node) ───────────
        _log_cache = state.get("log_cache") or {}
        if _log_cache.get("source") == "bigquery" and _log_cache.get("entries"):
            from src.integrations.gcp.log_cache_reader import get_cached_entries_for_alias
            logger.info(f"[gcp_node] BQ log_cache available ({_log_cache['total_entries']} entries)")
            for alias in query_targets:
                alias_sev = _severity_for_alias(alias)
                cached = get_cached_entries_for_alias(_log_cache, alias, alias_sev)
                if cached is not None:
                    all_raw_entries.extend(cached)
                    executed_queries.append({
                        "source": "bq_cache", "component": alias,
                        "result_count": len(cached), "status": "success",
                    })
                    exceptions_found = _extract_exception_traces(cached)
                    if exceptions_found:
                        if "exception_traces" not in evidence:
                            evidence["exception_traces"] = {}
                        for exc_type, occurrences in exceptions_found.items():
                            evidence["exception_traces"][exc_type] = occurrences

        # ── Parallel alias query execution (Cloud Logging API fallback) ───
        # Only runs if BQ cache didn't provide data
        _skip_cloud_logging_api = len(all_raw_entries) > 0
        if _skip_cloud_logging_api:
            logger.info(f"[gcp_node] skipping Cloud Logging API — using {len(all_raw_entries)} cached entries")

        def _query_alias(alias: str) -> dict:
            """Query a single alias, return structured result."""
            alias_sev = _severity_for_alias(alias)
            logger.info(f"[evidence_exec] source=gcp_logs component={alias} severity>={alias_sev}")
            if win_start and win_end:
                result = run_batched_query(
                    source="gcp_logs",
                    start_time=win_start,
                    end_time=win_end,
                    query_fn=_make_log_chunk_fn(alias, alias_sev),
                    context={"project_id": project_id},
                )
                entries = result.get("merged_results") or []
                status = "error" if result.get("degraded") else "success"
            else:
                from src.tools.gcp.logs import search_gcp_error_logs
                search_gcp_error_logs.invoke({
                    "project_id": project_id,
                    "service_name": alias,
                    "time_range": time_range,
                    "limit": 50,
                })
                entries = []
                status = "success"
            return {"alias": alias, "entries": entries, "status": status}

        # Fire all alias queries in parallel (all at once — GCP handles concurrency well)
        # Skip if BQ cache already populated all_raw_entries
        alias_results: list[dict] = []
        if not _skip_cloud_logging_api:
          with ThreadPoolExecutor(max_workers=min(8, len(query_targets))) as pool:
            futures = {pool.submit(_query_alias, alias): alias for alias in query_targets}
            for future in as_completed(futures):
                try:
                    alias_results.append(future.result())
                except Exception as e:
                    alias = futures[future]
                    logger.warning(f"[gcp_node] parallel alias query failed for {alias}: {e}")
                    alias_results.append({"alias": alias, "entries": [], "status": "error"})

        # Process results (preserve ordering for executed_queries)
        for ar in alias_results:
            alias = ar["alias"]
            entries = ar["entries"]
            status = ar["status"]

            executed_queries.append({
                "source": "gcp_logs",
                "component": alias,
                "result_count": len(entries),
                "status": status,
            })
            logger.info(f"[evidence_exec] source=gcp_logs component={alias} results={len(entries)}")
            all_raw_entries.extend(entries)

            # Gap #2 Fix: Extract exception traces
            exceptions_found = _extract_exception_traces(entries)
            if exceptions_found:
                if "exception_traces" not in evidence:
                    evidence["exception_traces"] = {}
                for exc_type, occurrences in exceptions_found.items():
                    evidence["exception_traces"][exc_type] = occurrences
                    logger.info(f"[exception_trace] type={exc_type} count={len(occurrences)}")

            terminate, term_reason = should_terminate_early({"error_logs": "\n".join(str(e) for e in entries)})
            if terminate:
                logger.info(f"[gcp_node] early_termination reason={term_reason}")
                break

        if use_window and not all_raw_entries:
            from src.graph.intelligence.alias_validator import next_window_minutes
            from datetime import datetime, timedelta
            try:
                current_start = datetime.fromisoformat(log_start.replace("Z", "+00:00"))
                current_end = datetime.fromisoformat(log_end.replace("Z", "+00:00"))
                current_minutes = int((current_end - current_start).total_seconds() / 60)
                next_minutes = next_window_minutes(current_minutes, has_evidence=False, confidence=0.0)
                if next_minutes:
                    half = next_minutes // 2
                    mid = current_start + (current_end - current_start) / 2
                    log_start = (mid - timedelta(minutes=half)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    log_end = (mid + timedelta(minutes=half)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    logger.info(f"[gcp_node] window_expanded to {next_minutes}m: {log_start} → {log_end}")
                    for alias in query_targets[:1]:
                        result = run_batched_query(
                            source="gcp_logs",
                            start_time=log_start,
                            end_time=log_end,
                            query_fn=_make_log_chunk_fn(alias, _severity_for_alias(alias)),
                            context={"project_id": project_id},
                        )
                        entries = result.get("merged_results") or []
                        all_raw_entries.extend(entries)
                        logger.info(f"[gcp_node] expanded_window alias={alias} results={len(entries)}")
            except Exception as exp:
                logger.warning(f"[gcp_node] window_expansion failed: {exp}")

        # ── Deduplication (runs for both BQ cache and Cloud Logging paths) ──
        seen_ids: set[str] = set()
        deduped_entries: list[dict] = []
        for e in all_raw_entries:
            key = e.get("insertId") or f"{e.get('timestamp','')}:{str(e.get('textPayload',''))[:80]}"
            if key not in seen_ids:
                seen_ids.add(key)
                deduped_entries.append(e)

        # FIX 1a: Fetch INFO-level precursor logs (deployment events, config changes)
        # These catch healthy→unhealthy transitions that severity>=WARNING misses
        _PRECURSOR_KEYWORDS = '("deployed" OR "deployment" OR "config" OR "restarting" OR "scaling" OR "rolling" OR "version" OR "release")'
        precursor_entries: list[dict] = []
        try:
            if win_start and win_end and query_targets:
                alias = query_targets[0]
                svc_filter = f" AND {_service_filter(alias, namespace)}" if alias else ""
                precursor_filter = f'{_gcp_time_filter(win_start, win_end)} AND severity=INFO{svc_filter} AND {_PRECURSOR_KEYWORDS}'
                precursor_raw = _query_logs(project_id, precursor_filter, limit=20)
                if precursor_raw and "error" not in precursor_raw[0]:
                    for e in precursor_raw:
                        p_key = e.get("insertId") or f"{e.get('timestamp','')}:{str(e.get('textPayload',''))[:80]}"
                        if p_key not in seen_ids:
                            seen_ids.add(p_key)
                            precursor_entries.append(e)
                    if precursor_entries:
                        logger.info(f"[gcp_node] precursor INFO logs found: {len(precursor_entries)}")
        except Exception as e:
            logger.debug(f"[gcp_node] precursor log fetch failed (non-critical): {e}")

        evidence["error_logs"] = _format_entries(deduped_entries) if deduped_entries else "No error logs found."
        if precursor_entries:
            evidence["precursor_logs"] = _format_entries(precursor_entries)
        evidence["queried_components"] = query_targets
        evidence["severity_floors"] = {a: _severity_for_alias(a) for a in query_targets}

        _sid = state.get("investigation_id", "")
        _sid = _sid.split(":", 1)[1] if ":" in _sid else (_sid or state.get("active_incident_id", ""))
        _dump_raw_logs(service, deduped_entries, session_id=_sid)

    except Exception as e:
        evidence["error_logs_error"] = str(e)
        evidence["queried_components"] = query_targets
        logger.warning(f"[gcp_node] log query failed: {e}")

    # ──────────────────────────────────────────────────────────
    # Collect metrics from parallel future (fired before log queries)
    # ──────────────────────────────────────────────────────────
    structured_metrics = {"source": "degraded"}
    _metrics_start = ""
    _metrics_end = ""
    if use_window:
        _metrics_start, _metrics_end = log_start, log_end
    elif incident_time:
        from src.utils.time_window import resolve_time_window
        _metrics_start, _metrics_end = resolve_time_window(incident_time, time_range)

    try:
        structured_metrics = _metrics_future.result(timeout=60)
        _metric_keys = [k for k in structured_metrics if k != "source" and isinstance(structured_metrics.get(k), list)]
        logger.info(f"[gcp_node] metrics returned: {len(_metric_keys)} types")
        if not _metric_keys:
            logger.warning(f"[gcp_node] NO METRICS FOUND in window")
    except Exception as e:
        logger.warning(f"[gcp_node] structured metrics failed: {e}")
    finally:
        _metrics_executor.shutdown(wait=False)

    # ──────────────────────────────────────────────────────────
    # FIX 1c: Run ensemble anomaly detection on metrics and inject results
    # ──────────────────────────────────────────────────────────
    ensemble_results: dict = {}
    try:
        if _metrics_start and _metrics_end:
            from src.incidents.metrics_signals import detect_metric_range_anomalies
            anomaly_events = detect_metric_range_anomalies(
                service_name=metrics_service,
                namespace=namespace,
                start_time=_metrics_start,
                end_time=_metrics_end,
                step="5m",
                incident_time=_metrics_start,
            )
            if anomaly_events:
                ensemble_results["anomaly_events"] = anomaly_events
                logger.info(f"[gcp_node] ensemble anomalies detected: {len(anomaly_events)}")

        # Inject resource limits from K8s for baseline context
        try:
            from src.integrations.kubernetes.kubernetes import _get_core, _labels, _ns
            core = _get_core()
            for label in _labels(metrics_service):
                pods = core.list_namespaced_pod(namespace=_ns(namespace), label_selector=label)
                if pods.items:
                    pod = pods.items[0]
                    for container in (pod.spec.containers or []):
                        res = container.resources
                        if res and res.limits:
                            ensemble_results["resource_limits"] = {
                                "cpu_limit": res.limits.get("cpu", ""),
                                "memory_limit": res.limits.get("memory", ""),
                                "cpu_request": (res.requests or {}).get("cpu", "") if res.requests else "",
                                "memory_request": (res.requests or {}).get("memory", "") if res.requests else "",
                            }
                            logger.info(f"[gcp_node] resource_limits injected: {ensemble_results['resource_limits']}")
                        break
                    break
        except Exception as e:
            logger.debug(f"[gcp_node] resource limits fetch failed (non-critical): {e}")

    except Exception as e:
        logger.warning(f"[gcp_node] ensemble detection failed (non-critical): {e}")

    evidence["observability_source"] = structured_metrics.get("source", "degraded")
    if evidence["observability_source"] == "degraded":
        evidence["health_summary_error"] = structured_metrics.get("error", "metrics unavailable")
        logger.warning(f"[gcp_node] metrics degraded: {structured_metrics.get('error')}")

    # ──────────────────────────────────────────────────────────
    # Traces
    # ──────────────────────────────────────────────────────────
    trace_data = []
    runtime_graph = {}
    dependency_chain = []

    if trace_ids:
        try:
            from src.integrations.gcp.gcp_traces import get_trace_details
            from src.tools.gcp.traces import get_trace_logs
            try:
                from src.core.data_events import emit_finding
                emit_finding({
                    "title": f"Fetching trace {trace_ids[0][:12]}...",
                    "description": f"Extracting spans from GCP Cloud Trace",
                    "severity": "info",
                    "service": service,
                })
            except Exception:
                pass
            trace_details = get_trace_details(trace_ids[0])
            spans = trace_details.get("spans", [])

            for span in spans:
                try:
                    from datetime import datetime, timezone
                    start = span.get("start_time", "")
                    end = span.get("end_time", "")
                    duration_ms = 0
                    if start and end:
                        s = datetime.fromisoformat(start.replace("Z", "+00:00"))
                        e = datetime.fromisoformat(end.replace("Z", "+00:00"))
                        duration_ms = round((e - s).total_seconds() * 1000, 2)
                except Exception:
                    duration_ms = 0

                trace_data.append({
                    "trace_id": trace_ids[0],
                    "span_id": span.get("span_id", ""),
                    "parent_span_id": span.get("parent_span_id", ""),
                    "service": span.get("service", ""),
                    "operation": span.get("name", ""),
                    "start_time": span.get("start_time", ""),
                    "duration_ms": duration_ms,
                    "status": span.get("status", "ok").lower(),
                })

            ordered_services = []
            for span in spans:
                svc = span.get("service", "")
                if svc and svc != "unknown" and svc not in ordered_services:
                    ordered_services.append(svc)

            for i in range(len(ordered_services) - 1):
                src = ordered_services[i]
                tgt = ordered_services[i + 1]
                if src not in runtime_graph:
                    runtime_graph[src] = []
                if tgt not in runtime_graph[src]:
                    runtime_graph[src].append(tgt)

            dependency_chain = ordered_services

            evidence["trace_logs"] = get_trace_logs.invoke({
                "trace_id": trace_ids[0],
                "severity": "ERROR",
                "service_name": service,
                "limit": 50,
            })

            logger.info(
                f"[gcp_node] traces returned {len(trace_data)} spans, "
                f"runtime graph nodes={len(runtime_graph)}"
            )
        except Exception as e:
            evidence["trace_logs_error"] = str(e)
            logger.warning(f"[gcp_node] trace extraction failed: {e}")

    # ──────────────────────────────────────────────────────────
    # Synthesize
    # ──────────────────────────────────────────────────────────

    def _build_metric_summary(signal: str, points: list) -> dict:
        if not points:
            return {
                "signal": signal,
                "available": False,
                "reason": "no_datapoints_returned",
                "datapoints": [],
                "summary": None,
            }
        values = [p["value"] for p in points if p.get("value") is not None]
        if not values:
            return {
                "signal": signal,
                "available": False,
                "reason": "all_values_null",
                "datapoints": [],
                "summary": None,
            }
        # Baseline: use first-half median as "normal" to compare peak against
        half = max(1, len(values) // 2)
        baseline_values = sorted(values[:half])
        baseline_p50 = baseline_values[len(baseline_values) // 2]
        baseline_p95 = baseline_values[int(len(baseline_values) * 0.95)] if len(baseline_values) > 1 else baseline_p50
        peak = max(values)
        anomaly_ratio = round(peak / baseline_p50, 2) if baseline_p50 > 0 else None
        summary = {
            "min": round(min(values), 2),
            "max": round(peak, 2),
            "avg": round(sum(values) / len(values), 2),
            "latest": round(values[-1], 2),
            "baseline_p50": round(baseline_p50, 2),
            "baseline_p95": round(baseline_p95, 2),
        }
        if anomaly_ratio is not None:
            summary["peak_vs_baseline"] = f"{anomaly_ratio}x"
            if anomaly_ratio >= 2.0:
                summary["anomaly_verdict"] = f"ANOMALY: peak is {anomaly_ratio}x above baseline p50"
        return {
            "signal": signal,
            "available": True,
            "datapoints_count": len(values),
            "unit": points[0].get("unit", ""),
            "summary": summary,
            "datapoints": points[-20:],
        }

    evidence["structured_metrics"] = {
        k: _build_metric_summary(k, structured_metrics.get(k, []))
        for k in structured_metrics
        if k != "source" and isinstance(structured_metrics.get(k), list)
    }
    evidence["structured_metrics"]["source"] = structured_metrics.get("source", "degraded")

    # FIX 1c: Inject ensemble anomaly verdicts and resource limits into evidence
    if ensemble_results.get("anomaly_events"):
        evidence["metric_anomalies"] = [
            {
                "signal": e.get("signal_type", ""),
                "severity": e.get("severity", ""),
                "message": e.get("message", ""),
                "timestamp": e.get("timestamp", ""),
                "value": e.get("metadata", {}).get("value"),
                "threshold": e.get("metadata", {}).get("threshold"),
            }
            for e in ensemble_results["anomaly_events"]
        ]
    if ensemble_results.get("resource_limits"):
        evidence["resource_limits"] = ensemble_results["resource_limits"]
    
    if use_window and structured_metrics.get("source") == "degraded":
        evidence["metrics_window_validation"] = {
            "status": "insufficient_data",
            "window_start": log_start,
            "window_end": log_end,
            "warning": "No metrics data found in incident window. RCA may correlate stale events."
        }
        logger.warning(f"[gcp_node] VALIDATION: No metrics in window {log_start} to {log_end}")
    
    # Gap #3 Fix: Generic event correlation (no hardcoded keywords)
    if all_raw_entries and evidence.get("structured_metrics"):
        correlation = _correlate_event_batch_to_spike(
            all_raw_entries,
            evidence.get("structured_metrics", {})
        )
        evidence["event_batch_correlation"] = correlation
        logger.info(f"[event_correlation] {correlation.get('correlation')} delay={correlation.get('delay_seconds')}s")

    # ──────────────────────────────────────────────────────────
    # RabbitMQ
    # ──────────────────────────────────────────────────────────
    rabbitmq_evidence: list[dict] = []
    try:
        # HISTORICAL FIX: Skip live RabbitMQ Management API for historical investigations.
        # The Management API shows CURRENT state only — not useful for incidents > 1 hour old.
        # Consumer disconnect evidence for historical already comes from GCP logs (BQ cache).
        _is_historical_rmq = False
        if incident_window:
            from datetime import datetime, timedelta, timezone
            try:
                _win_end = datetime.fromisoformat(
                    incident_window.gcp_end().replace("Z", "+00:00")
                )
                _is_historical_rmq = _win_end < (datetime.now(timezone.utc) - timedelta(hours=1))
            except Exception:
                pass

        if _is_historical_rmq:
            logger.info("[gcp_node] rabbitmq: SKIPPED — historical investigation, live Management API shows current state only")
        else:
            profile = state.get("service_criticality_profile") or {}
            messaging = profile.get("critical_dependencies", {}).get("messaging", {})
            if messaging.get("used") and messaging.get("criticality") in ("high", "medium"):
                from src.intelligence.rabbitmq.analyzer import analyze_rabbitmq_for_incident
                incident_time_rb = (
                    (log_start if use_window else None)
                    or parsed.get("incident_time", "")
                )
                rabbitmq_evidence = analyze_rabbitmq_for_incident(
                    service_name=service,
                    incident_time=incident_time_rb or "",
                    namespace=namespace or "",
                )
                if rabbitmq_evidence:
                    evidence["rabbitmq_findings"] = rabbitmq_evidence
                    try:
                        signal_types = [e.get('signal_type', 'unknown') if isinstance(e, dict) else 'unknown' for e in (rabbitmq_evidence if isinstance(rabbitmq_evidence, list) else [])]
                        logger.info(f"[gcp_node] rabbitmq findings={len(rabbitmq_evidence)} signals={signal_types}")
                    except Exception as sig_ex:
                        logger.warning(f"[gcp_node] rabbitmq signal extraction failed: {sig_ex}")
                else:
                    logger.info("[gcp_node] rabbitmq: no findings")
            else:
                logger.info("[gcp_node] rabbitmq: skipped — messaging not high/medium in profile")
    except Exception as e:
        logger.warning(f"[gcp_node] rabbitmq check failed: {e}")

    coverage = validate_evidence_coverage(
        evidence_plan=evidence_plan,
        executed_queries=executed_queries,
        state={**state, "raw_gcp_evidence": evidence},
    )
    evidence["coverage"] = coverage
    logger.info(
        f"[evidence_coverage] score={coverage['coverage_score']:.3f} "
        f"alias_coverage={coverage['alias_coverage_ratio']:.2f} "
        f"fatal_covered={coverage['fatal_needs_covered']}"
    )

    import time as _time
    _synth_start = _time.perf_counter()
    result = synthesize_gcp_finding(
        task=(
            f"Investigate GCP signals for service={service}, namespace={namespace}. "
            f"Queried components: {query_targets}. "
            f"Coverage score: {coverage['coverage_score']:.2f}. "
            + ("WARNING: OOM/crash/consumer death not confirmed absent — check findings carefully. " if not coverage['fatal_needs_covered'] else "")
        ),
        context=compact_context(state),
        tool_evidence=json.dumps(evidence, default=str),
    )
    _synth_dur = (_time.perf_counter() - _synth_start) * 1000
    try:
        from src.core.perf_tracker import get_tracker
        _t = get_tracker()
        if _t:
            _t.timings.append({"node": "gcp:llm_synthesis", "duration_ms": round(_synth_dur, 1)})
    except Exception:
        pass
    # Trace hook — log GCP agent findings
    try:
        from src.observability.trace_hooks import trace_agent_findings
        trace_state = dict(state)
        trace_state["gcp_findings"] = result.model_dump()
        trace_agent_findings(trace_state, agent="gcp")
    except Exception:
        pass

    return {
        "gcp_findings": result.model_dump(),
        "raw_gcp_evidence": evidence,
        "rabbitmq_evidence": rabbitmq_evidence,
        "metrics": structured_metrics,
        "trace_data": trace_data,
        "runtime_graph": runtime_graph,
        "dependency_chain": dependency_chain,
        "service_contexts": state.get("service_contexts") or {},
        "evidence_coverage": coverage,
        "completed_nodes": mark_completed(state, "gcp"),
    }
