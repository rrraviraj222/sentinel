"""
Intent Router
==============
Maps a user query to one of six InvestigationMode values.
All classification is delegated to the LLM via chat_intent_router.
The intent_classification prompt teaches the LLM about all patterns including
structural ones (e.g. 32-char hex = GCP trace ID).

Returns a LangGraph route string consumed by chat_graph conditional edges:
  "full_incident" | "k8s_only" | "gcp_only" | "code_only" | "knowledge_only" | "general_chat"

Also writes state["investigation_mode"] = InvestigationMode value so downstream
nodes can read it without re-classifying.
"""
from __future__ import annotations

import time

from src.common.logger import get_logger
from src.schemas.intent import InvestigationMode, RoutedIntent
from src.state.incident_state import IncidentState

logger = get_logger()

# ── Route string constants (used as LangGraph edge keys) ─────────────────────
ROUTE_FULL_INCIDENT  = "full_incident"
ROUTE_K8S_ONLY       = "k8s_only"
ROUTE_GCP_ONLY       = "gcp_only"
ROUTE_CODE_ONLY      = "code_only"
ROUTE_KNOWLEDGE_ONLY = "knowledge_only"
ROUTE_GENERAL_CHAT   = "general_chat"

_MODE_TO_ROUTE: dict[InvestigationMode, str] = {
    InvestigationMode.FULL_INCIDENT:  ROUTE_FULL_INCIDENT,
    InvestigationMode.K8S_ONLY:       ROUTE_K8S_ONLY,
    InvestigationMode.GCP_ONLY:       ROUTE_GCP_ONLY,
    InvestigationMode.CODE_ONLY:      ROUTE_CODE_ONLY,
    InvestigationMode.KNOWLEDGE_ONLY: ROUTE_KNOWLEDGE_ONLY,
    InvestigationMode.GENERAL_CHAT:   ROUTE_GENERAL_CHAT,
}

# ── LLM intent → InvestigationMode mapping ───────────────────────────────────
_LLM_INTENT_TO_MODE: dict[str, InvestigationMode] = {
    "investigate":       InvestigationMode.FULL_INCIDENT,
    "pipeline_failure":  InvestigationMode.FULL_INCIDENT,  # Pipeline goes through full graph → pipeline_investigation node
    "followup":          InvestigationMode.FULL_INCIDENT,
    "unknown":           InvestigationMode.FULL_INCIDENT,
    "direct_k8s":        InvestigationMode.K8S_ONLY,
    "direct_gcp":        InvestigationMode.GCP_ONLY,
    "direct_metrics":    InvestigationMode.GCP_ONLY,
    "direct_logs":       InvestigationMode.GCP_ONLY,
    "logs":              InvestigationMode.GCP_ONLY,
    "direct_code":       InvestigationMode.CODE_ONLY,
    "direct_knowledge":  InvestigationMode.KNOWLEDGE_ONLY,
    "summary":           InvestigationMode.FULL_INCIDENT,
    "recommendations":   InvestigationMode.FULL_INCIDENT,
}


def route_intent(state: IncidentState) -> str:
    """
    LangGraph conditional edge function.
    Classifies the query, writes state["investigation_mode"], returns route string.
    """
    try:
        raw = (state.get("raw_input") or "").strip()
        if not raw:
            _write_mode(state, InvestigationMode.FULL_INCIDENT, "empty input", 1.0)
            return ROUTE_GENERAL_CHAT

        # ── Structural pattern: pipeline/job URLs → FULL_INCIDENT + mark intent ──
        # Same approach as trace ID detection (32-char hex → GCP).
        # Pipeline URLs are structural — LLM confuses them with code/GitLab queries.
        import re
        if re.search(r"gitlab\.com/.+/-/(pipelines|jobs)/\d+", raw):
            state["router_classified_intent"] = "pipeline_failure"
            state["investigation_mode"] = InvestigationMode.FULL_INCIDENT.value
            return ROUTE_FULL_INCIDENT

        start = time.time()
        routed = _llm_classify(raw, state)
        latency_ms = round((time.time() - start) * 1000)
        route = _MODE_TO_ROUTE[routed.mode]

        _write_mode(state, routed.mode, routed.reason, routed.confidence)

        logger.info(
            f"[intent_router] mode={routed.mode.value} route={route} "
            f"confidence={routed.confidence:.2f} latency={latency_ms}ms "
            f"reason={routed.reason}"
        )

        return route
    except OSError:
        _write_mode(state, InvestigationMode.FULL_INCIDENT, "oserror", 0.0)
        return ROUTE_FULL_INCIDENT


def classify_intent(raw: str) -> RoutedIntent:
    """Pure classification — no state side-effects. Useful for testing."""
    return _llm_classify(raw, state={})


def _llm_classify(raw: str, state: dict) -> RoutedIntent:
    """
    Delegates to chat_intent_router LLM classifier.
    Maps its intent string to InvestigationMode.
    Falls back to FULL_INCIDENT on any error.
    """
    try:
        from src.graph.routers.chat_intent_router import _llm_classify as _chat_llm

        result = _chat_llm(raw)
        intent = result.get("intent", "unknown")
        mode = _LLM_INTENT_TO_MODE.get(intent, InvestigationMode.FULL_INCIDENT)

        # requires_live_service=False → treat as GENERAL_CHAT
        if not result.get("requires_live_service", True) and mode == InvestigationMode.FULL_INCIDENT:
            mode = InvestigationMode.GENERAL_CHAT

        return RoutedIntent(
            mode=mode,
            service_name=result.get("service_name"),
            namespace=result.get("namespace"),
            time_window=result.get("time_range"),
            trace_id=result.get("trace_id"),
            confidence=float(result.get("confidence", 0.5)),
            reason=result.get("reason", ""),
        )

    except Exception as e:
        logger.warning(f"[intent_router] LLM failed: {e} — defaulting to FULL_INCIDENT")
        return RoutedIntent(
            mode=InvestigationMode.FULL_INCIDENT,
            confidence=0.3,
            reason=f"llm_error: {str(e)[:80]}",
        )


def _write_mode(state: dict, mode: InvestigationMode, reason: str, confidence: float) -> None:
    """Write classification result into state for downstream nodes."""
    state["investigation_mode"] = mode.value
    state["router_classified_intent"] = mode.value
