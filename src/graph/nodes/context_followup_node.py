"""
Context Follow-up Node
========================
Detects follow-up questions and injects prior investigation context.
Runs between parse_input and context_resolver.
If no active context exists, passes through unchanged.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("context_followup", fallback={})
def context_followup_node(state: IncidentState) -> dict:
    raw = (state.get("raw_input", "") or "").strip()
    parsed = state.get("parsed_input", {}) or {}
    parsed_service = parsed.get("service_name", "")

    # ──────────────────────────────────────────────────────────
    # STEP 1: Always check enriched_trace cache FIRST (generic — works regardless
    # of whether service was parsed or not). If the query can be answered from
    # the cached trace data → instant response, no API calls.
    # ──────────────────────────────────────────────────────────
    enriched_trace = state.get("enriched_trace", {}) or {}
    if enriched_trace.get("success"):
        try:
            from src.integrations.gcp.trace_enrichment import lookup_enriched_trace

            # Determine service filter from parsed service or from raw query
            service_filter = ""
            if parsed_service and parsed_service != "unknown":
                service_filter = parsed_service
            # Also check if raw query mentions a specific service from the trace
            for svc_info in enriched_trace.get("services_involved", []):
                cn = (svc_info.get("container_name") or "").lower()
                ts = (svc_info.get("trace_service") or "").lower()
                if cn and cn in raw.lower():
                    service_filter = svc_info["container_name"]
                    break
                if ts and ts in raw.lower():
                    service_filter = svc_info["trace_service"]
                    break

            cached_answer = lookup_enriched_trace(enriched_trace, raw, service_filter)
            if cached_answer:
                logger.info(f"[FOLLOWUP] instant answer from enriched_trace cache, service_filter={service_filter}")
                import json
                context_str = json.dumps(cached_answer, default=str)[:3000]
                return {
                    "_followup_from_previous_findings": True,
                    "_previous_findings_context": context_str,
                    "_enriched_trace_hit": True,
                    "investigation_id": state.get("investigation_id", ""),
                    "previous_route": state.get("routing_mode", ""),
                }
        except Exception as et:
            logger.debug(f"[FOLLOWUP] enriched_trace lookup failed: {et}")

        # Cache didn't have the answer — but if service is from the trace,
        # still inject trace time window so any investigation uses correct period
        if parsed_service and parsed_service != "unknown" and enriched_trace.get("trace_start") and not parsed.get("incident_time"):
            service_in_trace = False
            for svc_info in enriched_trace.get("services_involved", []):
                cn = (svc_info.get("container_name") or "").lower()
                ts = (svc_info.get("trace_service") or "").lower()
                ps = parsed_service.lower()
                if ps in cn or ps in ts or cn in ps or ts in ps:
                    service_in_trace = True
                    break
            if service_in_trace:
                enriched = dict(parsed)
                enriched["incident_time"] = enriched_trace["trace_start"]
                enriched["incident_end_time"] = enriched_trace.get("trace_end", "")
                trace_duration_ms = enriched_trace.get("duration_ms", 0)
                buffer_minutes = max(10, int(trace_duration_ms / 60000) + 5)
                enriched["time_range"] = f"{buffer_minutes}m"
                logger.info(
                    f"[context_followup] service={parsed_service} is in active trace, "
                    f"injecting trace time window: {enriched['incident_time']} "
                    f"range={enriched['time_range']}"
                )
                return {
                    "parsed_input": enriched,
                    "previous_route": state.get("routing_mode", ""),
                }

    # ──────────────────────────────────────────────────────────
    # STEP 2: If service was already extracted and no enriched_trace context
    # applies, pass through (no follow-up injection needed)
    # ──────────────────────────────────────────────────────────
    if parsed_service and parsed_service != "unknown":
        logger.info(f"[context_followup] parser extracted service={parsed_service}, no context injection needed")
        return {"previous_route": state.get("routing_mode", "")}
    
    # Get all available context sources
    active_service = state.get("active_service", "")
    active_namespace = state.get("active_namespace", "")
    active_incident_id = state.get("active_incident_id", "")
    
    # Check conversation history for trace ID or investigation context
    investigation_id = state.get("investigation_id", "")
    chat_history = state.get("chat_history", []) or []
    previous_findings = state.get("direct_answer", "") or state.get("final_answer", "")
    
    # No context available at all
    if not any([active_service, investigation_id, chat_history, previous_findings]):
        logger.info(f"[context_followup] no context available, passing through")
        return {}
    
    # Detect if this is a follow-up question
    is_followup, reason = _detect_followup(raw, active_service, active_namespace, active_incident_id)
    
    if not is_followup:
        logger.info(f"[context_followup] not detected as follow-up, passing through")
        return {}
    
    # This IS a follow-up question
    logger.info(f"[FOLLOWUP DETECTED] reason={reason}")
    logger.info(f"[FOLLOWUP] query='{raw[:60]}' has_service={bool(active_service)} has_investigation={bool(investigation_id)} has_findings={bool(previous_findings)}")

    # For trace queries (no service), answer based on previous findings
    if not active_service and previous_findings:
        logger.info(f"[FOLLOWUP] trace/direct question, injecting previous findings as context")
        return {
            "_followup_from_previous_findings": True,
            "_previous_findings_context": previous_findings[:2000],
            "investigation_id": investigation_id,
            "previous_route": state.get("routing_mode", ""),
        }
    
    # Service-based follow-up: inject service context
    enriched = dict(parsed)
    if (not enriched.get("service_name") or enriched["service_name"] == "unknown") and active_service:
        enriched["service_name"] = active_service
        logger.info(f"[FOLLOWUP] injected service={active_service}")
    if (not enriched.get("namespace") or enriched["namespace"] == "unknown") and active_namespace:
        enriched["namespace"] = active_namespace
        logger.info(f"[FOLLOWUP] injected namespace={active_namespace}")
    
    # ──────────────────────────────────────────────────────────
    # Inject trace time window when follow-up mentions a service from enriched_trace.
    # Prevents full investigation from using "now - 30m" (wrong window) when the
    # user is asking about something that happened at trace time.
    # ──────────────────────────────────────────────────────────
    if enriched_trace.get("success") and enriched_trace.get("trace_start"):
        # Check if the follow-up mentions a service from the trace
        followup_service = enriched.get("service_name", "").lower()
        service_in_trace = False
        if followup_service:
            for svc_info in enriched_trace.get("services_involved", []):
                cn = (svc_info.get("container_name") or "").lower()
                ts = (svc_info.get("trace_service") or "").lower()
                if followup_service in cn or followup_service in ts or cn in followup_service or ts in followup_service:
                    service_in_trace = True
                    break
        # Also match if the raw query mentions any trace service
        if not service_in_trace:
            for svc_info in enriched_trace.get("services_involved", []):
                cn = (svc_info.get("container_name") or "").lower()
                ts = (svc_info.get("trace_service") or "").lower()
                if (cn and cn in raw.lower()) or (ts and ts in raw.lower()):
                    service_in_trace = True
                    break

        if service_in_trace and not enriched.get("incident_time"):
            # Inject trace time window so investigation queries the right period
            enriched["incident_time"] = enriched_trace["trace_start"]
            enriched["incident_end_time"] = enriched_trace.get("trace_end", "")
            # Set time_range to cover trace duration + buffer
            trace_duration_ms = enriched_trace.get("duration_ms", 0)
            buffer_minutes = max(10, int(trace_duration_ms / 60000) + 5)
            enriched["time_range"] = f"{buffer_minutes}m"
            logger.info(
                f"[FOLLOWUP] injected trace time window: "
                f"incident_time={enriched['incident_time']} "
                f"end={enriched.get('incident_end_time', '')} "
                f"range={enriched['time_range']}"
            )

    # Preserve incident_time and time_range from active context
    active_time = state.get("active_time_range", {})
    conv_ctx = state.get("conversation_context", {}) or {}
    incident_time = active_time.get("incident_time") or conv_ctx.get("incident_time", "")
    time_range = active_time.get("time_range") or conv_ctx.get("time_range", "")
    
    if time_range and not enriched.get("time_range"):
        enriched["time_range"] = time_range
    if incident_time and not enriched.get("incident_time"):
        enriched["incident_time"] = incident_time
    
    # Inject established facts context for LLM consistency
    established_facts = state.get("established_facts") or []
    facts_context = ""
    if established_facts:
        from src.state.established_facts import get_fact_context_for_prompt
        facts_context = get_fact_context_for_prompt(established_facts)

    logger.info(f"[FOLLOWUP CONTEXT] service={enriched.get('service_name')} namespace={enriched.get('namespace')} time_range={enriched.get('time_range')} established_facts={len(established_facts)}")

    return {
        "parsed_input": enriched,
        "previous_route": state.get("routing_mode", ""),
        "previous_domain": state.get("target_domain", ""),
        "conversation_context": conv_ctx,
        "investigation_id": investigation_id,
        "established_facts": established_facts,
        "_established_facts_context": facts_context,
    }


def _detect_followup(message: str, active_service: str, active_namespace: str, active_incident_id: str) -> tuple[bool, str]:
    """Let LLM decide if this is a follow-up, given full conversation context."""
    
    try:
        from src.core.llm import get_chat_llm, invoke_chain_with_retry
        from src.prompts.followup_detection import FOLLOWUP_DETECTION_PROMPT
        from src.schemas.intent import FollowupDetection

        llm = get_chat_llm().with_structured_output(FollowupDetection)
        chain = FOLLOWUP_DETECTION_PROMPT | llm

        result: FollowupDetection = invoke_chain_with_retry(chain, {
            "message": message,
            "active_service": active_service or "none",
            "active_namespace": active_namespace or "none",
            "active_incident_id": active_incident_id or "none",
        })

        return result.followup, result.reason

    except Exception as e:
        logger.warning(f"[FOLLOWUP DETECTION] LLM call failed: {e}")
        return False, ""
