import logging
from src.state.incident_state import IncidentState
from src.incidents.gcp_incident_investigator import investigate_incident_t0
from src.utils.time_window import time_range_to_minutes
from src.common.logger import get_logger

logger = get_logger()


def t0_root_candidate_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {})
    service = parsed.get("service_name", "unknown")
    trace_id = parsed.get("trace_id", "[]")
    from src.core.service_context import get_namespace_for_service
    namespace = get_namespace_for_service(state, service)

    incident_window = state.get("incident_window")

    if incident_window:
        incident_time     = incident_window.gcp_start()
        incident_end_time = incident_window.gcp_end()
        minutes = int(
            (incident_window.investigation_end - incident_window.investigation_start)
            .total_seconds() / 60
        )
        mode = getattr(incident_window, "mode", "unknown")
    else:
        time_range = parsed.get("time_range", "30m")
        minutes = time_range_to_minutes(time_range)
        incident_time = parsed.get("incident_time", "")
        incident_end_time = ""
        mode = "default"

    logger.info(
        f"[t0_root_candidate] using_window start={incident_time} end={incident_end_time} "
        f"mode={mode} minutes={minutes}"
    )
    logger.info(f"[t0_root_candidate] anchor={incident_time} service={service} namespace={namespace}")

    if not service or service == "unknown":
        return {
            "t0_context": {
                "success": False,
                "reason": "Service is unknown; T0 investigation skipped.",
            }
        }

    try:
        parsed = state.get("parsed_input", {}) or {}
        gcp_names = parsed.get("gcp_names") or []
        k8s_names = [parsed.get("k8s_name", "")] if parsed.get("k8s_name") else []

        # Use component resolution from control plane (set by resolve_components_node).
        # Falls back to resolve_query_targets if not yet in state.
        component_resolution = state.get("component_resolution") or {}
        resolved_components = component_resolution.get("components") or []
        query_targets = component_resolution.get("query_names") or []

        if not query_targets:
            from src.graph.intelligence.evidence_planner import resolve_query_targets
            query_targets, _ = resolve_query_targets(service, namespace, gcp_names, k8s_names)

        # Merge explicit parser names
        for n in gcp_names + k8s_names:
            if n and n not in query_targets:
                query_targets.insert(0, n)

        logger.info(f"[t0_root_candidate] resolved_components={query_targets}")

        # Pass log_cache if available (from log_prefetch_node via BigQuery)
        log_cache = state.get("log_cache") or {}
        logger.info(
            f"[t0_root_candidate] log_cache available={bool(log_cache)} "
            f"source={log_cache.get('source', 'none')} "
            f"entries={len(log_cache.get('entries', []))}"
        )

        result = investigate_incident_t0(
            service_name=service,
            minutes=minutes,
            incident_time=incident_time,
            incident_end_time=incident_end_time,
            trace_id=trace_id,
            namespace=namespace,
            service_aliases=query_targets,
            session_id=(
                state.get("investigation_id", "").split(":", 1)[1]
                if ":" in state.get("investigation_id", "")
                else (state.get("investigation_id", "") or state.get("active_incident_id", ""))
            ),
            log_cache=log_cache,
            _investigation_id=state.get("investigation_id", ""),
        )
        # Guard against None return (can happen if investigate_incident_t0 crashes internally)
        if result is None:
            logger.warning("[t0_root_candidate] investigate_incident_t0 returned None, treating as no-result")
            result = {"t0": None, "confidence": 0, "success": False, "reason": "T0 function returned None"}
        logger.info(
            f"[t0_root_candidate] result: t0={result.get('t0')} "
            f"confidence={result.get('confidence')} "
            f"service={result.get('first_abnormal_service', '')} "
            f"signal={result.get('first_abnormal_signal', '')} "
            f"fused_count={len(result.get('fused_results', []))}"
        )

        # Trace hook — T0 detection is a major step
        try:
            from src.observability.trace_hooks import trace_t0_detection
            trace_t0_detection(state, t0_context=result)
        except Exception:
            pass

        return {
            "t0_context": result,
            "probable_root_cause": result.get("probable_root_cause"),
            "fused_evidence": result.get("fused_results", []),
            "t0_window": {
                "start": incident_time,
                "end": incident_end_time,
                "mode": mode,
            },
        }
    except Exception as e:
        import traceback
        logger.warning(f"[t0_root_candidate] T0 investigation failed: {e}\n{traceback.format_exc()}")
        return {
            "t0_context": {
                "success": False,
                "reason": str(e),
                "service": service,
            }
        }
