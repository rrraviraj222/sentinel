"""
Chat Intent Router
===================
Semantic intent classification with structured output.
Returns route string for LangGraph conditional edges.
"""

import re
import time

from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()

# Map structured intents to LangGraph route keys
_INTENT_TO_ROUTE = {
    "direct_k8s":        "direct_k8s",
    "direct_gcp":        "direct_gcp",
    "direct_metrics":    "direct_gcp",   # metrics go through GCP agent
    "direct_logs":       "logs",
    "direct_code":       "direct_code",
    "direct_knowledge":  "direct_knowledge",
    "investigate":       "investigate",
    "pipeline_failure":  "pipeline_failure",
    "summary":           "summary",
    "recommendations":   "recommendations",
    "followup":          "investigate",  # follow-ups re-enter investigation pipeline
    "unknown":           "investigate",
}

# Map intent → agent domain for set_direct_mode
_INTENT_TO_DOMAIN = {
    "direct_k8s":        "k8s",
    "direct_gcp":        "gcp",
    "direct_metrics":    "gcp",
    "direct_logs":       "gcp",
    "direct_code":       "code",
    "direct_knowledge":  "knowledge",
}

VALID_ROUTES = {
    "direct_gcp", "direct_k8s", "direct_code", "direct_knowledge",
    "investigate", "logs", "summary", "recommendations", "pipeline_failure",
}


def chat_intent_router(state: IncidentState) -> str:
    try:
        raw = (state.get("raw_input", "") or "").strip()

        if not raw:
            return "investigate"

        # ── Structural pattern: pipeline/job URLs (same approach as trace ID detection) ──
        if re.search(r"gitlab\.com/.+/-/(pipelines|jobs)/\d+", raw):
            logger.info("[intent_router] GitLab pipeline/job URL detected → pipeline_failure")
            state["router_classified_intent"] = "pipeline_failure"
            state["requires_live_service"] = True
            return "pipeline_failure"

        start = time.time()
        prev_domain = state.get("previous_domain", "") or state.get("router_classified_domain", "")
        prev_summary = (state.get("direct_answer") or state.get("final_answer") or "")[:200]
        result = _llm_classify(raw, prev_domain=prev_domain, prev_summary=prev_summary)
        latency_ms = round((time.time() - start) * 1000)

        intent              = result.get("intent", "investigate")
        domain              = result.get("domain", "")
        confidence          = result.get("confidence", 0.5)
        reason              = result.get("reason", "")
        needs_clarification = result.get("needs_clarification", False)

        confidence = max(0.0, min(1.0, confidence))  # clamp to [0, 1]
        route = _INTENT_TO_ROUTE.get(intent, "investigate")

        # Guidance/how-to questions don't need full investigation pipeline
        # Respect already-propagated requires_live_service from outer graph
        requires_live = result.get("requires_live_service", True)
        if state.get("requires_live_service") is False:
            requires_live = False
        # Deterministic override: code guidance/integration questions need code agent, not live telemetry
        _CODE_GUIDANCE_KW = ("integrate", "how can i", "how do i", "how to", "step by step", "what changes", "what should", "what do i need", "what needs to change")
        if requires_live and domain in ("code", "knowledge") and any(kw in raw.lower() for kw in _CODE_GUIDANCE_KW):
            # Check if prior turn was code domain — if so, this is a code follow-up
            if prev_domain == "code" or domain == "code":
                requires_live = False
                domain = "code"  # force domain to code so we get GitLab tools
        if not requires_live and route == "investigate":
            # Use domain (possibly corrected above), fallback to _INTENT_TO_DOMAIN, fallback to knowledge
            effective_domain = domain or _INTENT_TO_DOMAIN.get(intent, "") or "knowledge"
            route = f"direct_{effective_domain}" if not effective_domain.startswith("direct_") else effective_domain
            if route not in VALID_ROUTES:
                route = "direct_knowledge"

        # Propagate extracted entities into state (only non-null values)
        _apply_entities(state, result)

        if needs_clarification:
            state["needs_clarification"] = True
            state["clarification_reason"] = reason

        logger.info(
            f"[intent_router] intent={intent} domain={domain} "
            f"confidence={confidence:.2f} needs_clarification={needs_clarification} "
            f"reason={reason} route={route}"
        )

        # Store classified intent+domain so set_direct_mode can skip re-classification
        state["router_classified_intent"] = intent
        state["requires_live_service"] = requires_live
        if route.startswith("direct_"):
            state["router_classified_domain"] = domain or _INTENT_TO_DOMAIN.get(intent, route.replace("direct_", ""))

        _record(state, raw, route, latency_ms, confidence)

        return route
    except OSError:
        return "investigate"


def _llm_classify(message: str, prev_domain: str = "", prev_summary: str = "") -> dict:
    """Returns structured intent dict via Pydantic structured output."""
    try:
        from src.core.llm import get_chat_llm
        from src.prompts.intent_classification import INTENT_CLASSIFICATION_PROMPT
        from src.schemas.intent import IntentClassification

        llm = get_chat_llm().with_structured_output(IntentClassification)
        chain = INTENT_CLASSIFICATION_PROMPT | llm
        # Enrich message with previous turn context for domain stickiness
        enriched = message
        if prev_domain or prev_summary:
            ctx_parts = []
            if prev_domain:
                ctx_parts.append(f"previous turn domain: {prev_domain}")
            if prev_summary:
                ctx_parts.append(f"previous answer was about: {prev_summary}")
            enriched = f"[Context: {', '.join(ctx_parts)}]\n{message}"
        result: IntentClassification = chain.invoke({"message": enriched})

        data = result.model_dump()

        # Validate intent
        if data["intent"] not in _INTENT_TO_ROUTE:
            logger.warning(f"[intent_router] unknown intent '{data['intent']}', falling back to investigate")
            data["intent"] = "investigate"

        return data

    except Exception as e:
        logger.warning(f"[intent_router] LLM failed: {e}, falling back to investigate")
        return {"intent": "investigate", "domain": "", "confidence": 0.5, "reason": str(e)[:100]}


def _apply_entities(state: dict, result: dict) -> None:
    """Write extracted entities into state without overwriting existing values."""
    entity_fields = {
        "service_name":  "service_name",
        "namespace":     "resolved_namespace",
        "time_range":    "time_range",
        "deployment_id": "deployment_id",
        "trace_id":      "trace_id",
    }
    for result_key, state_key in entity_fields.items():
        value = result.get(result_key)
        if value and not state.get(state_key):
            state[state_key] = value


def _record(state: dict, query: str, route: str, latency_ms: int, confidence: float) -> None:
    """Record routing metric. Never fails."""
    try:
        from src.observability.routing_metrics import record_routing_metric
        record_routing_metric({
            "query": query[:200],
            "route_selected": route,
            "routing_mode": "direct" if route.startswith("direct_") else route,
            "latency_ms": latency_ms,
            "confidence": confidence,
            "thread_id": state.get("investigation_id", ""),
        })
    except Exception as e:
        logger.debug(f"[intent_router] routing metric record failed: {e}")

