import logging
from src.state.incident_state import IncidentState
from src.incidents.gcp_incident_investigator import investigate_incident_t0
from src.utils.time_window import time_range_to_minutes

logger = logging.getLogger(__name__)

def trace_investigation_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {})
    service = parsed.get("service_name", "unknown")
    trace_ids = parsed.get("trace_id", [])
    trace_id = trace_ids[0] if trace_ids else ""
    time_range = parsed.get("time_range","last_30_min")
    incident_time=parsed.get("incident_time", "")
    minutes = time_range_to_minutes(time_range)

    logger.info(
        f"Running trace-first investigation trace_id={trace_id}"
    )

    try:
        # Emit finding event
        try:
            from src.core.data_events import emit_finding
            emit_finding({
                "title": f"Analyzing trace {trace_id[:12]}...",
                "description": f"Extracting spans and call chain from trace {trace_id}",
                "severity": "info",
                "service": service,
            })
        except Exception:
            pass

        # Assuming investigate_incident_t0 can handle trace IDs
        result = investigate_incident_t0(
            service_name=service,
            minutes=minutes,
            incident_time=incident_time,
            trace_id=trace_id
        )
        
        # Emit completion
        try:
            from src.core.data_events import emit_finding
            if result.get("success", True):
                emit_finding({
                    "title": "Trace analysis complete",
                    "description": f"Analyzed {len(result.get('trace_rankings', []))} trace rankings",
                    "severity": "info",
                    "service": service,
                })
        except Exception:
            pass

        # ──────────────────────────────────────────────────────────
        # Build enriched trace state (Cloud Trace + BQ logs merge)
        # ──────────────────────────────────────────────────────────
        enriched_trace = _build_enriched_trace_state(trace_id)

        return {
            "trace_investigation": result,
            "trace_rankings": result.get("trace_rankings", []),
            "enriched_trace": enriched_trace,
        }
    except Exception as e:
        logger.warning(f"Trace investigation failed: {e}")
        try:
            from src.core.data_events import emit_finding
            emit_finding({
                "title": "Trace analysis error",
                "description": str(e)[:200],
                "severity": "error",
                "service": service,
            })
        except Exception:
            pass
        return {
            "trace_investigation": {
                "success": False,
                "reason": str(e)
            }
        }


def _build_enriched_trace_state(trace_id: str) -> dict:
    """
    Build enriched trace structure from BQ logs.
    Avoids calling Cloud Trace API again (already called by investigate_incident_t0).
    Uses BQ logs which are reliable and have span_ids + timestamps.
    """
    if not trace_id:
        return {}

    try:
        from src.integrations.gcp.bigquery_logs import fetch_trace_logs
        from src.integrations.gcp.trace_enrichment import build_enriched_trace

        # Fetch correlated logs from BQ (graceful — returns None if unavailable)
        bq_logs = None
        try:
            bq_logs = fetch_trace_logs(trace_id)
            if bq_logs:
                logger.info(f"[trace_enrichment] BQ logs fetched: {len(bq_logs)} entries")
            else:
                logger.info("[trace_enrichment] BQ unavailable or no logs")
                return {"trace_id": trace_id, "success": False, "reason": "bq_unavailable"}
        except Exception as bq_err:
            logger.warning(f"[trace_enrichment] BQ fetch failed: {bq_err}")
            return {"trace_id": trace_id, "success": False, "reason": str(bq_err)}

        # Build enriched structure from BQ logs (no spans needed for basic enrichment)
        enriched = build_enriched_trace(
            trace_id=trace_id,
            spans=[],  # Don't re-fetch from Cloud Trace
            bq_logs=bq_logs,
        )
        # BQ-only enrichment is still useful for follow-ups
        if enriched.get("total_bq_logs", 0) > 0:
            enriched["success"] = True

        logger.info(
            f"[trace_enrichment] built enriched_trace: "
            f"services={len(enriched.get('services_involved', []))} "
            f"call_chain={len(enriched.get('call_chain', []))} "
            f"bq_services={len(enriched.get('bq_logs_by_service', {}))}"
        )
        return enriched

    except Exception as e:
        logger.warning(f"[trace_enrichment] enrichment failed (non-critical): {e}")
        return {"trace_id": trace_id, "success": False, "reason": str(e)}
