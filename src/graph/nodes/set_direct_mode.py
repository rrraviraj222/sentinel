"""
Set Direct Mode
================
Marks state as direct routing, classifies target domain via LLM,
stores direct_question, and records domain routing metric.
"""

import time

from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.core.execution_events import emit_event

logger = get_logger()

DOMAIN_MAP = {
    "direct_gcp": "gcp",
    "direct_k8s": "k8s",
    "direct_code": "code",
    "direct_knowledge": "knowledge",
    "direct_metrics": "gcp",
    "direct_logs": "gcp",
}


def set_direct_mode_node(state: IncidentState) -> dict:
    raw = (state.get("raw_input", "") or "").strip()
    emit_event("set_direct_mode", "running", reason="Classify domain for direct answer")

    start = time.time()
    # Use domain already classified by chat_intent_router if available
    domain = state.get("router_classified_domain") or _classify_domain(raw)
    latency_ms = round((time.time() - start) * 1000)

    logger.info(f"[DIRECT ROUTE] domain={domain} | question='{raw[:80]}' | {latency_ms}ms")
    emit_event("set_direct_mode", "completed", duration_ms=latency_ms,
              summary=f"domain={domain}")

    # Record metric
    try:
        from src.observability.routing_metrics import record_routing_metric
        record_routing_metric({
            "query": raw[:200],
            "route_selected": f"direct_{domain}",
            "target_domain": domain,
            "routing_mode": "direct",
            "latency_ms": latency_ms,
            "fallback_used": False,
            "thread_id": state.get("investigation_id", ""),
        })
    except Exception:
        pass

    # Derive investigation mode from the router's already-classified intent
    router_intent = state.get("router_classified_intent") or ""
    investigation_mode = _derive_investigation_mode(router_intent, domain)
    logger.info(f"[DIRECT ROUTE] investigation_mode={investigation_mode} (from intent={router_intent})")

    return {
        "routing_mode": "direct",
        "target_domain": domain,
        "direct_question": raw,
        "retry_agent": domain,
        "investigation_mode": investigation_mode,
    }


# Map router intents to investigation modes — no keywords needed
_INTENT_MODE_MAP = {
    "direct_metrics": "metrics_query",
    "direct_logs":    "metrics_query",
    "direct_gcp":     "metrics_query",
    "direct_k8s":     "inventory",
    "direct_code":    "inventory",
    "direct_knowledge": "inventory",
    "investigate":    "incident_rca",
    "followup":       "incident_rca",
}


def _derive_investigation_mode(router_intent: str, domain: str) -> str:
    """Derive mode from the intent already classified by chat_intent_router."""
    if router_intent in _INTENT_MODE_MAP:
        return _INTENT_MODE_MAP[router_intent]
    # Fallback: gcp/metrics domain → metrics_query, else incident_rca
    if domain in ("gcp", "metrics"):
        return "metrics_query"
    return "incident_rca"


def _classify_domain(message: str) -> str:
    """Fallback domain classification when router didn't set _router_domain."""
    try:
        from src.core.llm import get_chat_llm, invoke_chain_with_retry
        from src.prompts.intent_classification import INTENT_CLASSIFICATION_PROMPT
        from src.schemas.intent import IntentClassification

        llm = get_chat_llm().with_structured_output(IntentClassification)
        chain = INTENT_CLASSIFICATION_PROMPT | llm
        result: IntentClassification = invoke_chain_with_retry(chain, {"message": message})

        return DOMAIN_MAP.get(result.intent, "knowledge")

    except Exception as e:
        logger.warning(f"[DIRECT ROUTE] Domain classification failed: {e}")
        return "knowledge"
