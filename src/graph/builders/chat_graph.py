from langgraph.graph import StateGraph, END

from src.state.incident_state import IncidentState

from src.graph.nodes.parser_input import parse_input_node
from src.graph.nodes.logs_chat import logs_chat_node
from src.graph.nodes.rca_summary import rca_summary_node
from src.graph.nodes.recommendation_chat import recommendation_chat_node

from src.graph.routers.chat_intent_router import chat_intent_router
from src.graph.routers.intent_router import (
    route_intent,
    ROUTE_FULL_INCIDENT, ROUTE_K8S_ONLY, ROUTE_GCP_ONLY,
    ROUTE_CODE_ONLY, ROUTE_KNOWLEDGE_ONLY, ROUTE_GENERAL_CHAT,
)

from src.graph.builders.incident_graph import build_graph
from src.graph.builders.direct_agent_graph import build_direct_agent_graph

from src.common.logger import get_logger
from src.core.execution_events import emit_event

logger = get_logger()

# ── Per-thread session state helpers ─────────────────────────────────────────
# All mutable state is stored in Streamlit session_state keyed by thread_id.
# This is safe for multi-user sessions — no process-global dicts.
#
# Keys used in st.session_state:
#   _pending[thread_id]       — pending confirmation dict
#   _route_ctx[thread_id]     — last outer route context dict
#   _session_states[thread_id] — full investigation state

_PENDING_KEY    = "_pending"
_ROUTE_CTX_KEY  = "_route_ctx"


def _get_st_dict(key: str) -> dict:
    """Get a per-thread dict from Streamlit session_state. Falls back to module-level dict."""
    try:
        import streamlit as st
        if key not in st.session_state:
            st.session_state[key] = {}
        return st.session_state[key]
    except Exception:
        # Outside Streamlit (tests, CLI) — use module-level fallback
        return _MODULE_FALLBACK.setdefault(key, {})


# Module-level fallback for non-Streamlit contexts (tests, CLI)
_MODULE_FALLBACK: dict = {}


def _get_pending(thread_id: str) -> dict:
    return _get_st_dict(_PENDING_KEY).get(thread_id, {})


def _set_pending(thread_id: str, value: dict) -> None:
    _get_st_dict(_PENDING_KEY)[thread_id] = value


def _clear_pending(thread_id: str) -> None:
    _get_st_dict(_PENDING_KEY).pop(thread_id, None)


def _get_route_ctx(thread_id: str) -> dict:
    return _get_st_dict(_ROUTE_CTX_KEY).get(thread_id, {})


def _set_route_ctx(thread_id: str, value: dict) -> None:
    _get_st_dict(_ROUTE_CTX_KEY)[thread_id] = value


# ── Backward-compat shim ──────────────────────────────────────────────────────
# incident_app.py calls PENDING_CONFIRMATION.clear() and PENDING_CONFIRMATION.pop().
# We expose a thread-aware proxy that routes to the current thread's pending dict.
# The proxy uses the last-used thread_id stored in session_state.

class _PendingProxy:
    """
    Proxy for PENDING_CONFIRMATION that routes to per-thread session_state.
    Supports dict-like access: get, set, pop, clear, update, __contains__, __bool__.
    """
    def _thread_id(self) -> str:
        try:
            import streamlit as st
            tid = st.session_state.get("_current_thread_id")
            if tid:
                return tid
        except Exception:
            pass
        # Fallback: check module-level dict (used in tests and CLI)
        return _MODULE_FALLBACK.get("_current_thread_id", "default")

    def _data(self) -> dict:
        return _get_pending(self._thread_id())

    def _save(self, d: dict) -> None:
        _set_pending(self._thread_id(), d)

    def get(self, key, default=None):
        return self._data().get(key, default)

    def __getitem__(self, key):
        return self._data()[key]

    def __setitem__(self, key, value):
        d = dict(self._data())
        d[key] = value
        self._save(d)

    def __delitem__(self, key):
        d = dict(self._data())
        d.pop(key, None)
        self._save(d)

    def __contains__(self, key):
        return key in self._data()

    def __bool__(self):
        return bool(self._data())

    def __iter__(self):
        return iter(self._data())

    def items(self):
        return self._data().items()

    def keys(self):
        return self._data().keys()

    def values(self):
        return self._data().values()

    def pop(self, key, *args):
        d = dict(self._data())
        result = d.pop(key, *args)
        self._save(d)
        return result

    def clear(self):
        self._save({})

    def update(self, other: dict) -> None:
        d = dict(self._data())
        d.update(other)
        self._save(d)

    def __repr__(self):
        return repr(self._data())


# Public name kept for backward compat with incident_app.py
PENDING_CONFIRMATION = _PendingProxy()


def _get_session_state(thread_id: str) -> dict:
    """Get previous investigation state for this session thread."""
    try:
        import streamlit as st
        states = st.session_state.get("_session_states", {})
        result = states.get(thread_id, {})
        logger.info(f"[session] thread_id={thread_id} loaded_previous_state={bool(result)}")
        return result
    except Exception:
        return {}


def _set_session_state(thread_id: str, state: dict) -> None:
    """Store investigation state for this session thread."""
    try:
        import streamlit as st
        if "_session_states" not in st.session_state:
            st.session_state["_session_states"] = {}
        st.session_state["_session_states"][thread_id] = dict(state)
    except Exception:
        pass


def _get_pending_env(thread_id: str) -> dict | None:
    """Read confirmed environment from per-thread pending state."""
    pending = _get_pending(thread_id)
    if pending.get("type") == "environment" and pending.get("_confirmed"):
        return {
            "namespace": pending["_confirmed_namespace"],
            "original_raw": pending.get("_original_raw_input", ""),
            "original_service": pending.get("_original_service", ""),
        }
    return None


def _get_pending_entity(thread_id: str) -> dict | None:
    """Read confirmed entity from per-thread pending state."""
    pending = _get_pending(thread_id)
    if pending.get("type") == "entity" and pending.get("_confirmed"):
        return {
            "canonical_service_name": pending["_confirmed_canonical"],
            "original_user_service_input": pending.get("original_user_service_input", ""),
            "resolved_namespace": pending.get("resolved_namespace", ""),
            "_original_raw_input": pending.get("_original_raw_input", ""),
            "_incident_time": pending.get("_incident_time", ""),
            "_time_range": pending.get("_time_range", "30m"),
        }
    return None




def _looks_like_new_investigation(raw_lower: str) -> bool:
    """Kept for backward compat — now delegated to hybrid detector."""
    from src.graph.intelligence.conversation_transition import _NEW_INVESTIGATION_SIGNALS
    return any(s in raw_lower for s in _NEW_INVESTIGATION_SIGNALS)


def investigate_node(state: IncidentState) -> dict:
    """Runs the full incident graph."""
    emit_event("investigate", "running", reason="Running full incident investigation graph")

    thread_id = state.get("investigation_id") or state.get("active_incident_id") or "default"
    pending = _get_pending(thread_id)
    route_ctx = _get_route_ctx(thread_id)

    # Store current thread_id so _PendingProxy can find it
    try:
        import streamlit as st
        st.session_state["_current_thread_id"] = thread_id
    except Exception:
        pass

    invoke_state = {
        "raw_input": state.get("raw_input", ""),
        "chat_history": state.get("chat_history", []),
        "user_id": state.get("user_id", "default"),
        "user_email": state.get("user_email", ""),
        "active_service": state.get("active_service", ""),
        "active_namespace": state.get("active_namespace", ""),
        "active_incident_id": state.get("active_incident_id", ""),
        "investigation_id": state.get("investigation_id", ""),
        "active_time_range": state.get("active_time_range", {}),
        "conversation_context": state.get("conversation_context", {}),
        "enriched_trace": state.get("enriched_trace", {}),
        "requires_live_service": route_ctx.get("requires_live_service", True),
        "router_classified_intent": route_ctx.get("router_classified_intent", ""),
        "router_classified_domain": route_ctx.get("router_classified_domain", ""),
        # Clear stale direct-answer fields so previous turn's results don't bleed into RCA rendering
        "final_answer": None,
        "final_rca": None,
        "direct_answer": None,
    }

    # Pass outer parsed_input to inner graph so it skips redundant LLM parse
    outer_parsed = state.get("parsed_input")
    if outer_parsed and outer_parsed.get("service_name") and outer_parsed["service_name"] != "unknown":
        invoke_state["parsed_input"] = outer_parsed
        if state.get("incident_window"):
            invoke_state["incident_window"] = state["incident_window"]

    # If environment was just confirmed, re-run original query with namespace pre-set
    env_confirmed = state.get("_env_confirmed") or _get_pending_env(thread_id)
    if env_confirmed:
        invoke_state["raw_input"] = env_confirmed["original_raw"]
        invoke_state["active_namespace"] = env_confirmed["namespace"]
        original_service = env_confirmed.get("original_service", "")
        active_time = state.get("active_time_range", {}) or {}
        if original_service:
            invoke_state["parsed_input"] = {
                "service_name": original_service,
                "namespace": env_confirmed["namespace"],
                "incident_time": active_time.get("incident_time", ""),
                "time_range": active_time.get("time_range", "30m"),
            }

    # If entity was just confirmed, inject canonical name
    entity_confirmed = state.get("user_selected_entity") or _get_pending_entity(thread_id)
    if entity_confirmed:
        original_raw = entity_confirmed.get("_original_raw_input", "") or state.get("_confirmed_raw_input", "")
        invoke_state["raw_input"] = original_raw or invoke_state["raw_input"]
        invoke_state["original_user_service_input"] = entity_confirmed.get("original_user_service_input", "")
        active_time = state.get("active_time_range", {}) or {}
        incident_time = entity_confirmed.get("_incident_time") or active_time.get("incident_time", "")
        time_range = entity_confirmed.get("_time_range") or active_time.get("time_range", "30m")
        invoke_state["parsed_input"] = {
            "service_name": entity_confirmed["canonical_service_name"],
            "namespace": entity_confirmed.get("resolved_namespace", ""),
            "incident_time": incident_time,
            "time_range": time_range,
            "repo_url": pending.get("repo_url", ""),
            "repo_slug": pending.get("repo_slug", ""),
        }
        invoke_state["user_selected_entity"] = entity_confirmed

    # Carry forward resolved service from previous turn
    if not entity_confirmed and not env_confirmed:
        preserved_canonical = pending.get("canonical_service_name", "")
        preserved_repo_url = pending.get("repo_url", "")
        preserved_repo_slug = pending.get("repo_slug", "")
        preserved_namespace = pending.get("resolved_namespace", "")

        if preserved_canonical:
            from src.graph.nodes.parser_input import _extract_repo_url
            from src.graph.intelligence.conversation_transition import detect_transition

            raw_msg = invoke_state.get("raw_input", "")
            _, new_slug = _extract_repo_url(raw_msg)

            # Get previous findings summary for LLM context
            _prev_findings = ""
            _prev_session = _get_session_state(thread_id)
            for _fk in ("gcp_findings", "k8s_findings", "code_findings", "knowledge_findings"):
                _f = _prev_session.get(_fk)
                if _f and isinstance(_f, dict):
                    _agentic = _f.get("_agentic_result") or {}
                    _prev_findings = _agentic.get("answer") or _f.get("summary") or ""
                    if _prev_findings:
                        break
            if not _prev_findings:
                _prev_findings = _prev_session.get("direct_answer") or _prev_session.get("final_answer") or ""
            # Ensure it's a string before slicing
            if not isinstance(_prev_findings, str):
                _prev_findings = str(_prev_findings) if _prev_findings else ""

            transition = detect_transition(
                raw=raw_msg,
                preserved_canonical=preserved_canonical,
                preserved_repo_slug=preserved_repo_slug,
                preserved_namespace=preserved_namespace,
                chat_history=invoke_state.get("chat_history", []),
                new_repo_slug=new_slug,
                previous_findings_summary=_prev_findings[:2000],
            )

            logger.info(
                f"[transition] result={transition['transition']} "
                f"confidence={transition['confidence']:.2f} "
                f"carry_context={transition['should_carry_context']} "
                f"reason={transition['reason']}"
            )

            if transition["should_carry_context"]:
                existing_parsed = invoke_state.get("parsed_input") or {}
                # Always compute preserved incident_time regardless of whether service_name is set
                _prev_time = _get_session_state(thread_id).get("active_time_range") or {}
                _prev_first_failure = (_get_session_state(thread_id).get("first_failure_event") or {}).get("timestamp", "")
                _preserved_incident_time = (
                    pending.get("incident_time")
                    or _prev_first_failure
                    or _prev_time.get("incident_time", "")
                )
                logger.info(
                    f"[investigate_node] carry_forward: "
                    f"pending.incident_time={pending.get('incident_time', 'none')!r} "
                    f"first_failure_event.ts={(_prev_first_failure or 'none')!r} "
                    f"active_time_range.incident_time={(_prev_time.get('incident_time', '') or 'none')!r} "
                    f"resolved={(_preserved_incident_time or 'none')!r}"
                )
                if not existing_parsed.get("service_name") or existing_parsed.get("service_name") == "unknown":
                    invoke_state["parsed_input"] = {
                        **existing_parsed,
                        "service_name": preserved_canonical,
                        "repo_url": preserved_repo_url,
                        "repo_slug": preserved_repo_slug,
                        "incident_time": existing_parsed.get("incident_time") or _preserved_incident_time,
                        "time_range": existing_parsed.get("time_range") or _prev_time.get("time_range", "30m"),
                    }
                    invoke_state["user_selected_entity"] = {
                        "canonical_service_name": preserved_canonical,
                        "resolved_namespace": preserved_namespace,
                        "user_confirmed": True,
                    }
                elif _preserved_incident_time and not existing_parsed.get("incident_time"):
                    # Service name already resolved but incident_time missing — inject it
                    logger.info(f"[investigate_node] injecting incident_time={_preserved_incident_time} into existing parsed_input")
                    invoke_state["parsed_input"] = {
                        **existing_parsed,
                        "incident_time": _preserved_incident_time,
                        "time_range": existing_parsed.get("time_range") or _prev_time.get("time_range", "30m"),
                    }
            else:
                # Clear preserved context so new service resolves cleanly
                new_pending = {k: v for k, v in pending.items()
                               if k not in ("canonical_service_name", "repo_url", "repo_slug")}
                _set_pending(thread_id, new_pending)

    if state.get("user_approved_investigation") and pending.get("type") == "escalation":
        original_raw = pending.get("_original_raw_input", "")
        if original_raw:
            invoke_state["raw_input"] = original_raw
        invoke_state["user_approved_investigation"] = True
        service = pending.get("service", "")
        namespace = pending.get("namespace", "")
        incident_time = pending.get("_incident_time", "")
        time_range = pending.get("_time_range", "30m")
        if service:
            invoke_state["parsed_input"] = {
                "service_name": service,
                "namespace": namespace,
                "incident_time": incident_time,
                "time_range": time_range,
            }
        logger.info(f"[ESCALATION APPROVAL] running full investigation for: {original_raw[:60]} incident_time={incident_time}")

    # ──────────────────────────────────────────────────────────
    # EARLY TERMINATION: If enriched_trace has data for this service,
    # let LLM decide if it can answer from cached trace data or needs full investigation.
    # ──────────────────────────────────────────────────────────
    enriched_trace = state.get("enriched_trace") or {}
    if enriched_trace.get("success"):
        try:
            import json as _json

            raw = state.get("raw_input", "")
            parsed = state.get("parsed_input") or invoke_state.get("parsed_input") or {}
            service_filter = parsed.get("service_name", "") if parsed.get("service_name") != "unknown" else ""

            # Check if the asked service is in the trace
            service_in_trace = False
            if service_filter:
                for svc_info in enriched_trace.get("services_involved", []):
                    cn = (svc_info.get("container_name") or "").lower()
                    ts = (svc_info.get("trace_service") or "").lower()
                    sf = service_filter.lower()
                    if sf in cn or sf in ts or cn in sf or ts in sf:
                        service_in_trace = True
                        break

            if service_in_trace:
                # Build a compact context from enriched_trace for the LLM to answer
                trace_context = {
                    "trace_id": enriched_trace.get("trace_id", ""),
                    "trace_start": enriched_trace.get("trace_start", ""),
                    "trace_end": enriched_trace.get("trace_end", ""),
                    "duration_ms": enriched_trace.get("duration_ms", 0),
                    "services_involved": enriched_trace.get("services_involved", []),
                    "findings": enriched_trace.get("findings", {}),
                }
                # Include BQ logs for the specific service (capped)
                bq_logs = enriched_trace.get("bq_logs_by_service", {})
                service_logs = []
                for key, logs in bq_logs.items():
                    if service_filter.lower() in key.lower():
                        service_logs = logs[:20]
                        break
                if service_logs:
                    trace_context["service_logs"] = service_logs

                context_str = _json.dumps(trace_context, default=str)[:4000]

                # Let LLM decide: can it answer from this context?
                from src.core.llm import get_chat_llm
                llm = get_chat_llm()
                decision_prompt = (
                    f"You have cached trace data from a previous analysis. "
                    f"User is asking: \"{raw}\"\n\n"
                    f"CACHED TRACE DATA:\n{context_str}\n\n"
                    f"Can you answer the user's question from this cached data ONLY?\n\n"
                    f"RESPOND WITH NEEDS_INVESTIGATION if ANY of these apply:\n"
                    f"- User asks for 'root cause analysis', 'RCA', 'investigate', or 'full investigation'\n"
                    f"- User needs live K8s state (pods, restarts, deployments)\n"
                    f"- User needs current metrics (CPU, memory, latency)\n"
                    f"- User needs code changes, MRs, or deployment history\n"
                    f"- User needs information NOT present in the cached data above\n"
                    f"- The question requires deeper analysis beyond what logs show\n\n"
                    f"RESPOND WITH THE ANSWER DIRECTLY only if:\n"
                    f"- User asks a simple factual question (what error, which service, what happened)\n"
                    f"- The cached data fully contains the answer\n"
                    f"- No live system access is needed\n\n"
                    f"Answer:"
                )
                llm_response = llm.invoke(decision_prompt)
                answer_text = llm_response.content if hasattr(llm_response, 'content') else str(llm_response)

                if "NEEDS_INVESTIGATION" not in answer_text:
                    logger.info(f"[investigate_node] LLM answered from enriched_trace — skipping full investigation")
                    merged = dict(state)
                    merged["direct_answer"] = answer_text
                    merged["final_answer"] = answer_text
                    merged["routing_mode"] = "direct"
                    merged["target_domain"] = "gcp"
                    merged["confidence"] = "high"
                    merged["active_service"] = service_filter or state.get("active_service", "")
                    merged["active_namespace"] = state.get("active_namespace", "production")
                    emit_event("investigate", "completed", summary="enriched_trace_llm_answer")
                    return merged
                else:
                    logger.info(f"[investigate_node] LLM says NEEDS_INVESTIGATION — proceeding with full investigation")
        except Exception as _et:
            logger.debug(f"[investigate_node] enriched_trace early check failed: {_et}")

    result = incident_graph.invoke(invoke_state)

    _set_session_state(thread_id, dict(result))
    emit_event("investigate", "completed", summary=f"nodes={len(result.get('completed_nodes', []))}")

    # Clear pending after successful execution
    if not result.get("environment_confirmation_required") and not result.get("entity_confirmation_required"):
        preserved = {
            k: pending[k]
            for k in ("repo_url", "repo_slug", "canonical_service_name", "resolved_namespace")
            if k in pending and pending[k]
        }
        _set_pending(thread_id, preserved)

    merged = dict(state)
    merged.update(result)
    return merged


def hydrate_previous_state(state: IncidentState) -> dict:
    thread_id = state.get("investigation_id") or state.get("active_incident_id") or "default"
    previous = _get_session_state(thread_id)
    merged = dict(previous)
    merged.update(state)
    # Always re-classify intent from current raw_input — never carry over stale
    # investigation_mode from a previous turn (it would misroute the current query).
    stale = {k: merged.pop(k, None) for k in ("investigation_mode", "router_classified_domain", "router_classified_intent")}
    logger.info(
        f"[hydrate_previous_state] thread={thread_id} "
        f"stripped_stale={stale} "
        f"raw_input={merged.get('raw_input','')[:60]!r}"
    )
    return merged


def _chat_router(state: IncidentState) -> str:
    """
    Top-level router for chat_graph.

    Priority:
    1. Pending confirmation (env / entity / escalation) → always investigate
    2. intent_router classification → one of 6 modes
    """
    raw = (state.get("raw_input", "") or "").strip()
    thread_id = state.get("investigation_id") or state.get("active_incident_id") or "default"

    # Store current thread_id so _PendingProxy can find it
    try:
        import streamlit as st
        st.session_state["_current_thread_id"] = thread_id
    except Exception:
        pass

    pending = _get_pending(thread_id)

    # ── Pending confirmation handling ────────────────────────────────────────────
    if pending:
        pending_type = pending.get("type", "")

        if pending_type == "environment":
            _check_env_confirmation(raw, thread_id)
            return "investigate"

        elif pending_type == "entity":
            result = _check_entity_confirmation(raw, thread_id)
            if result:
                return "investigate"
            _set_pending(thread_id, {})
            # fall through to normal routing

        elif pending_type == "escalation":
            result = _check_escalation_approval(raw, thread_id)
            if result == "approved":
                return "investigate"
            elif result == "dismissed":
                _set_pending(thread_id, {})
                return "answer"
            else:
                _set_pending(thread_id, {})
                # fall through to normal routing

    # ── Normal routing via intent_router ─────────────────────────────────────
    # investigation_mode and router_classified_domain were already written
    # into state by _pre_route_node. Read them back to determine the route.
    investigation_mode = state.get("investigation_mode") or ""
    _MODE_TO_ROUTE = {
        "K8S_ONLY":       ROUTE_K8S_ONLY,
        "GCP_ONLY":       ROUTE_GCP_ONLY,
        "CODE_ONLY":      ROUTE_CODE_ONLY,
        "KNOWLEDGE_ONLY": ROUTE_KNOWLEDGE_ONLY,
        "FULL_INCIDENT":  ROUTE_FULL_INCIDENT,
        "GENERAL_CHAT":   ROUTE_GENERAL_CHAT,
    }
    route = _MODE_TO_ROUTE.get(investigation_mode.upper())
    logger.info(
        f"[_chat_router] ENTER investigation_mode={investigation_mode!r} "
        f"mode_lookup_result={route!r} "
        f"raw={state.get('raw_input','')[:50]!r}"
    )
    if not route:
        # Fallback: run route_intent if pre_route_node didn't set investigation_mode
        route = route_intent(state)

    logger.info(
        f"[_chat_router] investigation_mode={investigation_mode!r} "
        f"router_classified_domain={state.get('router_classified_domain')!r} "
        f"route={route}"
    )

    # Store route context per-thread (replaces _LAST_OUTER_ROUTE_CONTEXT global)
    _set_route_ctx(thread_id, {
        "requires_live_service": state.get("requires_live_service", True),
        "router_classified_intent": state.get("router_classified_intent", ""),
        "router_classified_domain": state.get("router_classified_domain", ""),
    })

    # summary / recommendations still go through hydrate_state
    # logs is now handled by direct_agent (K8s pod logs) or GCP agent
    # Only override if we don't already have a direct domain route
    _DIRECT_ROUTES = {ROUTE_K8S_ONLY, ROUTE_GCP_ONLY, ROUTE_CODE_ONLY, ROUTE_KNOWLEDGE_ONLY}
    if route not in _DIRECT_ROUTES:
        inner_route = chat_intent_router(state)
        if inner_route in ("summary", "recommendations"):
            return inner_route
        # Pipeline failure — route to full incident graph (pipeline_investigation node handles it there)
        if inner_route == "pipeline_failure":
            logger.info("[_chat_router] pipeline_failure detected → routing to investigate")
            return "investigate"
        # Honor direct domain routes from inner router (e.g. follow-up code questions)
        _INNER_DIRECT_MAP = {
            "direct_k8s": ROUTE_K8S_ONLY,
            "direct_gcp": ROUTE_GCP_ONLY,
            "direct_code": ROUTE_CODE_ONLY,
            "direct_knowledge": ROUTE_KNOWLEDGE_ONLY,
        }
        if inner_route in _INNER_DIRECT_MAP:
            mapped = _INNER_DIRECT_MAP[inner_route]
            _INNER_DOMAIN = {
                ROUTE_K8S_ONLY: "k8s",
                ROUTE_GCP_ONLY: "gcp",
                ROUTE_CODE_ONLY: "code",
                ROUTE_KNOWLEDGE_ONLY: "knowledge",
            }
            overridden_domain = _INNER_DOMAIN[mapped]
            logger.info(f"[_chat_router] inner router override: {route} -> {mapped} domain={overridden_domain}")
            # Store overridden domain in route_ctx so _direct_agent_node can read it
            _set_route_ctx(thread_id, {
                "requires_live_service": state.get("requires_live_service", True),
                "router_classified_intent": state.get("router_classified_intent", ""),
                "router_classified_domain": overridden_domain,
                "_overridden_domain": overridden_domain,
            })
            return mapped

    return route


def _check_env_confirmation(raw: str, thread_id: str = "default") -> bool:
    """Check if user is confirming a namespace."""
    pending = _get_pending(thread_id)
    available = pending.get("available_namespaces", [])
    if not available:
        try:
            from src.graph.nodes.environment_resolution_node import _extract_all_namespaces, _load_env_registry
            available = list(set(_extract_all_namespaces(_load_env_registry())))
        except Exception:
            pass
    raw_lower = raw.lower().strip()

    confirmed_ns = None
    for ns in available:
        if raw_lower == ns.lower():
            confirmed_ns = ns
            break
    if not confirmed_ns and raw_lower.isdigit():
        idx = int(raw_lower) - 1
        unique_ns = sorted(set(available))
        if 0 <= idx < len(unique_ns):
            confirmed_ns = unique_ns[idx]
    if not confirmed_ns:
        confirmed_ns = _llm_check_env_confirmation(raw, available)

    if confirmed_ns:
        logger.info(f"[ENV CONFIRMED] namespace={confirmed_ns}")
        new_pending = dict(pending)
        new_pending["_confirmed"] = True
        new_pending["_confirmed_namespace"] = confirmed_ns
        _set_pending(thread_id, new_pending)
        try:
            from src.memory.user_context_memory import update_user_environment
            update_user_environment(
                pending.get("user_id", "default"),
                pending.get("region", ""),
                pending.get("cluster", ""),
                confirmed_ns,
                email=pending.get("user_email", ""),
            )
        except Exception:
            pass
        return True
    return False


def _llm_check_env_confirmation(raw: str, available: list) -> str | None:
    """Use LLM to detect namespace confirmation."""
    try:
        from src.core.llm import get_chat_llm
        from langchain_core.prompts import ChatPromptTemplate

        prompt = ChatPromptTemplate.from_messages([
            ("system", """The user was asked to select a namespace from: {namespaces}
Determine which namespace they selected.
Respond with ONLY the namespace name, or "none" if unclear."""),
            ("human", "{message}"),
        ])

        llm = get_chat_llm()
        chain = prompt | llm
        response = chain.invoke({"message": raw, "namespaces": ", ".join(available)})
        text = (response.content if hasattr(response, "content") else str(response)).strip().lower()

        for ns in available:
            if ns.lower() == text:
                return ns

        return None
    except Exception:
        return None


def _check_entity_confirmation(raw: str, thread_id: str = "default") -> bool:
    """Use LLM to detect entity confirmation."""
    pending = _get_pending(thread_id)
    canonical = pending.get("canonical_service_name", "")
    candidates = pending.get("entity_candidates", [])

    try:
        from src.core.llm import get_chat_llm
        from src.prompts.confirmation_detection import CONFIRMATION_DETECTION_PROMPT

        llm = get_chat_llm()
        chain = CONFIRMATION_DETECTION_PROMPT | llm
        candidates_str = ", ".join(c.get("canonical", "") for c in (candidates or [])[:5]) or "none"
        response = chain.invoke({
            "message": raw,
            "suggested_service": canonical,
            "candidates": candidates_str,
        })
        text = response.content if hasattr(response, "content") else str(response)
        confirmed, service = _parse_entity_confirmation(text, canonical, candidates)

        if confirmed and service:
            logger.info(f"[ENTITY CONFIRMED] user confirmed: '{service}'")
            new_pending = dict(pending)
            new_pending["_confirmed"] = True
            new_pending["_confirmed_canonical"] = service
            _set_pending(thread_id, new_pending)
            return True
        return False
    except Exception as e:
        logger.warning(f"[ENTITY CONFIRMED] LLM detection failed: {e}")
        return False


def _parse_entity_confirmation(text: str, canonical: str, candidates: list) -> tuple[bool, str]:
    text_lower = text.lower().strip()
    confirmed = False
    service = ""

    for line in text_lower.split("\n"):
        line = line.strip()
        if line.startswith("confirmed:"):
            confirmed = "true" in line
        elif line.startswith("service:"):
            service = line.replace("service:", "").strip()

    if confirmed and not service:
        service = canonical

    if service in ("suggested", "the suggested service", canonical.lower()):
        service = canonical

    if confirmed and service:
        all_options = [canonical] + [c.get("canonical", "") for c in (candidates or [])]
        for opt in all_options:
            if opt.lower() == service.lower():
                return True, opt
        return True, service

    return confirmed, service


def _check_escalation_approval(raw: str, thread_id: str = "default") -> str:
    """Detect if user approved, dismissed, or asked a new question."""
    pending = _get_pending(thread_id)
    raw_lower = raw.lower().strip()
    approve_signals = ("yes", "y", "investigate", "run", "go", "ok", "sure", "do it", "proceed")
    dismiss_signals = ("no", "n", "dismiss", "skip", "cancel", "stop", "nope", "not now")

    if any(raw_lower == s or raw_lower.startswith(s + " ") for s in approve_signals):
        logger.info("[ESCALATION APPROVAL] user approved investigation")
        new_pending = dict(pending)
        new_pending["_confirmed"] = True
        _set_pending(thread_id, new_pending)
        return "approved"

    if any(raw_lower == s or raw_lower.startswith(s + " ") for s in dismiss_signals):
        logger.info("[ESCALATION APPROVAL] user dismissed investigation")
        return "dismissed"

    if len(raw_lower) > 20 or any(w in raw_lower for w in ("why", "what", "how", "show", "give", "can you", "get", "check", "analyze", "logs", "metrics", "cpu", "memory")):
        logger.info(f"[ESCALATION APPROVAL] new query detected: '{raw_lower[:60]}'")
        return "new_query"

    logger.info(f"[ESCALATION APPROVAL] ambiguous reply '{raw_lower}' — treating as dismiss")
    return "dismissed"


from src.common.timing import timed_node as _timed_node


@_timed_node("pre_route")
def _pre_route_node(state: IncidentState) -> dict:
    """
    Runs BEFORE the conditional router.
    Its return dict is merged into state by LangGraph — this is the ONLY
    place where we can reliably write investigation_mode and
    router_classified_domain so that _direct_agent_node sees them.
    """
    thread_id = state.get("investigation_id") or state.get("active_incident_id") or "default"
    pending = _get_pending(thread_id)

    # ── Step 1: classify intent and write domain into state ──────────────────────────────
    # route_intent uses the deterministic keyword classifier (no LLM cost).
    # We call it here so the result is in the state dict that LangGraph
    # passes to _direct_agent_node.
    _MODE_TO_DOMAIN = {
        "k8s_only":       "k8s",
        "gcp_only":       "gcp",
        "code_only":      "code",
        "knowledge_only": "knowledge",
    }
    route = route_intent(state)          # writes investigation_mode into state
    domain_from_route = _MODE_TO_DOMAIN.get(route)

    # Build the base update dict that is ALWAYS returned
    updates: dict = {}
    if domain_from_route:
        updates["investigation_mode"]       = route.upper()      # "K8S_ONLY"
        updates["router_classified_domain"] = domain_from_route  # "k8s"
        logger.info(
            f"[pre_route_node] route={route} "
            f"investigation_mode={route.upper()} "
            f"domain={domain_from_route}"
        )

    # ── Step 2: inject pending confirmation if present ─────────────────────────────────
    if not pending or not pending.get("_confirmed"):
        return updates

    pending_type = pending.get("type", "")

    if pending_type == "environment":
        namespace = pending["_confirmed_namespace"]
        original_raw = pending.get("_original_raw_input", "")
        original_service = pending.get("_original_service", "")
        logger.info(f"[ENV CONFIRMED] injecting namespace={namespace} service={original_service}")
        return {**updates, "_env_confirmed": {
            "namespace": namespace,
            "original_raw": original_raw,
            "original_service": original_service,
        }}

    elif pending_type == "entity":
        confirmed_canonical = pending["_confirmed_canonical"]
        original_input = pending.get("original_user_service_input", "")
        original_raw = pending.get("_original_raw_input", "")
        logger.info(f"[ENTITY CONFIRMED] injecting: canonical={confirmed_canonical}")
        return {**updates,
            "user_selected_entity": {
                "canonical_service_name": confirmed_canonical,
                "original_user_service_input": original_input,
                "resolved_namespace": pending.get("resolved_namespace", ""),
                "user_confirmed": True,
            },
            "_confirmed_raw_input": original_raw,
        }

    elif pending_type == "escalation":
        service = pending.get("service", "")
        namespace = pending.get("namespace", "")
        logger.info(f"[ESCALATION APPROVAL] injecting approved investigation: service={service}")
        return {**updates,
            "user_approved_investigation": True,
            "parsed_input": {
                "service_name": service,
                "namespace": namespace,
            } if service else {},
        }

    return updates


def _post_investigate_node(state: IncidentState) -> dict:
    """Store pending confirmation state for next turn."""
    thread_id = state.get("investigation_id") or state.get("active_incident_id") or "default"

    if state.get("environment_confirmation_required"):
        parsed = state.get("parsed_input", {}) or {}
        original_service = parsed.get("service_name", "")
        if original_service == "unknown":
            original_service = ""
        _set_pending(thread_id, {
            "type": "environment",
            "available_namespaces": state.get("available_namespaces", []),
            "region": state.get("resolved_region", ""),
            "cluster": state.get("resolved_cluster", ""),
            "user_id": state.get("user_id", "default"),
            "user_email": state.get("user_email", ""),
            "_original_raw_input": state.get("raw_input", ""),
            "_original_service": original_service,
        })
        logger.info(f"[ENV CONFIRMATION REQUIRED] stored pending (service={original_service})")

    elif state.get("entity_confirmation_required"):
        parsed = state.get("parsed_input", {}) or {}
        _set_pending(thread_id, {
            "type": "entity",
            "canonical_service_name": state.get("canonical_service_name", ""),
            "original_user_service_input": state.get("original_user_service_input", ""),
            "entity_candidates": state.get("entity_candidates", []),
            "resolved_namespace": state.get("resolved_namespace", ""),
            "_original_raw_input": state.get("raw_input", ""),
            "_incident_time": parsed.get("incident_time", ""),
            "_time_range": parsed.get("time_range", "30m"),
            "repo_url": state.get("repo_url", "") or parsed.get("repo_url", ""),
            "repo_slug": state.get("repo_slug", "") or parsed.get("repo_slug", ""),
            "unresolved_service_allowed": state.get("unresolved_service_allowed", False),
        })
        logger.info(f"[ENTITY CONFIRMATION REQUIRED] stored pending: '{state.get('original_user_service_input')}' -> '{state.get('canonical_service_name')}'")

    elif state.get("escalation_card_shown") and not state.get("user_approved_investigation"):
        parsed = state.get("parsed_input", {}) or {}
        _set_pending(thread_id, {
            "type": "escalation",
            "service": parsed.get("service_name", ""),
            "namespace": state.get("resolved_namespace", ""),
            "_original_raw_input": state.get("raw_input", ""),
            "_incident_time": parsed.get("incident_time", "") or (state.get("active_time_range") or {}).get("incident_time", ""),
            "_time_range": parsed.get("time_range", "") or (state.get("active_time_range") or {}).get("time_range", "30m"),
            "escalation_reason": state.get("escalation_reason", []),
        })
        logger.info(f"[ESCALATION CARD] stored pending for service={parsed.get('service_name')}")

    # Always preserve resolved incident time into pending for the next follow-up.
    # Priority: parsed_input > active_time_range > first_failure_event
    # first_failure_event can be a bad default like 2026-06-01T00:00:00+00:00
    def _clean_ts(ts):
        if not ts:
            return ""
        ts = str(ts).strip("`'\" ").split("+")[0].rstrip("Z") + "Z"
        return ts if "T" in ts and len(ts) >= 16 else ""
    _first_failure_ts = (state.get("first_failure_event") or {}).get("timestamp", "")
    _active_ts = (state.get("active_time_range") or {}).get("incident_time", "")
    _parsed_ts = (state.get("parsed_input") or {}).get("incident_time", "")
    _resolved_incident_time = _clean_ts(_parsed_ts) or _clean_ts(_active_ts) or _clean_ts(_first_failure_ts)
    logger.info(
        f"[post_investigate] incident_time_sources: "
        f"parsed_input={(_parsed_ts or 'none')!r} "
        f"active_time_range={(_active_ts or 'none')!r} "
        f"first_failure_event={(_first_failure_ts or 'none')!r} "
        f"resolved={(_resolved_incident_time or 'none')!r}"
    )
    if _resolved_incident_time:
        existing_pending = _get_pending(thread_id)
        existing_pending["incident_time"] = _resolved_incident_time
        _set_pending(thread_id, existing_pending)
        logger.info(f"[post_investigate] preserved incident_time={_resolved_incident_time} for follow-ups")

    return state


incident_graph = build_graph()
direct_graph   = build_direct_agent_graph()


def _post_direct_agent_node(state: IncidentState) -> dict:
    """Persist resolved service, namespace and incident time into pending state for follow-ups."""
    thread_id = state.get("investigation_id") or state.get("active_incident_id") or "default"

    # Save session state so next turn can access findings
    _set_session_state(thread_id, dict(state))

    canonical = (
        state.get("canonical_service_name")
        or state.get("active_service")
        or (state.get("parsed_input") or {}).get("service_name", "")
    )

    # For trace/agentic queries where service is discovered during analysis,
    # try to extract the primary service from findings text
    if not canonical or canonical.lower() in ("", "unknown"):
        canonical = _extract_service_from_findings(state)

    if canonical and canonical.lower() not in ("", "unknown"):
        existing = _get_pending(thread_id)
        existing["canonical_service_name"] = canonical
        existing["resolved_namespace"] = (
            state.get("resolved_namespace")
            or state.get("active_namespace")
            or existing.get("resolved_namespace", "")
        )
        existing["repo_url"] = state.get("repo_url", "") or existing.get("repo_url", "")
        existing["repo_slug"] = state.get("repo_slug", "") or existing.get("repo_slug", "")

        # Preserve incident time from direct findings (e.g. first error span in trace)
        # so follow-up full investigations use the correct historical window
        _incident_time = (
            (state.get("active_time_range") or {}).get("incident_time")
            or (state.get("parsed_input") or {}).get("incident_time")
            or _extract_incident_time_from_findings(state)
        )
        if _incident_time:
            existing["incident_time"] = _incident_time

        _set_pending(thread_id, existing)
        logger.info(
            f"[post_direct_agent] preserved canonical={canonical} "
            f"namespace={existing['resolved_namespace']} "
            f"incident_time={_incident_time or 'none'} for follow-ups"
        )
    return state


def _extract_incident_time_from_findings(state: dict) -> str:
    """Extract the earliest error span start_time from trace data in findings.
    Falls back to LLM extraction from the answer text."""

    # First try: extract directly from trace span data (most reliable)
    for key in ("gcp_findings", "k8s_findings"):
        finding = state.get(key)
        if not finding or not isinstance(finding, dict):
            continue
        agentic = finding.get("_agentic_result") or {}

        # Check if trace data was stored in tool results
        tool_results = agentic.get("tool_results") or []
        for tr in tool_results:
            if not isinstance(tr, dict):
                continue
            spans = tr.get("spans") or []
            error_times = [
                s["start_time"] for s in spans
                if isinstance(s, dict) and s.get("start_time") and s.get("status") == "ERROR"
            ]
            if error_times:
                earliest = sorted(error_times)[0]
                if not earliest.endswith("Z"):
                    earliest = earliest.split("+")[0] + "Z"
                logger.info(f"[extract_incident_time] span start_time: {earliest}")
                return earliest

        # Second try: LLM on the answer text
        answer = agentic.get("answer") or finding.get("summary") or ""
        if not answer or len(answer) < 20:
            logger.info(f"[extract_incident_time] {key} answer too short ({len(answer)} chars), skipping")
            continue
        logger.info(f"[extract_incident_time] calling LLM on {key} answer ({len(answer)} chars)")
        try:
            from src.core.llm import get_chat_llm
            from langchain_core.prompts import ChatPromptTemplate
            prompt = ChatPromptTemplate.from_messages([
                ("system", (
                    "Extract the timestamp of the first error or failure from this investigation output. "
                    "Return only the timestamp in ISO 8601 UTC format like 2026-06-04T11:53:45Z. "
                    "If no specific error timestamp is mentioned, return unknown."
                )),
                ("human", "{findings}"),
            ])
            llm = get_chat_llm()
            response = (prompt | llm).invoke({"findings": answer[:1500]})
            extracted = (response.content if hasattr(response, "content") else str(response)).strip().strip("`'\" ")
            logger.info(f"[extract_incident_time] LLM returned: {extracted!r}")
            if extracted and extracted.lower() != "unknown" and "T" in extracted and len(extracted) >= 16:
                # Normalise to Z format — strip timezone suffix, add Z
                extracted = extracted.split("+")[0].rstrip("Z") + "Z"
                logger.info(f"[extract_incident_time] resolved: {extracted}")
                return extracted
            logger.info(f"[extract_incident_time] LLM returned unknown or no T-separator, skipping")
        except Exception as e:
            logger.warning(f"[extract_incident_time] LLM failed: {e}")
    logger.info("[extract_incident_time] no timestamp found in findings")
    return ""


def _extract_service_from_findings(state: dict) -> str:
    """Use LLM to pick the service that is actually failing from agent findings."""
    for key in ("gcp_findings", "k8s_findings", "code_findings", "knowledge_findings"):
        finding = state.get(key)
        if not finding or not isinstance(finding, dict):
            continue
        agentic = finding.get("_agentic_result") or {}
        answer = agentic.get("answer") or finding.get("summary") or ""
        if not answer or len(answer) < 20:
            continue
        try:
            from src.core.llm import get_chat_llm
            from langchain_core.prompts import ChatPromptTemplate
            prompt = ChatPromptTemplate.from_messages([
                ("system", (
                    "Read this investigation output and return only the name of the service that has "
                    "the error or is failing. Ignore services that were called successfully or are healthy. "
                    "Return only the service name as plain text. If unclear return unknown."
                )),
                ("human", "{findings}"),
            ])
            llm = get_chat_llm()
            response = (prompt | llm).invoke({"findings": answer[:2000]})
            extracted = (response.content if hasattr(response, "content") else str(response)).strip().strip("'\" ")
            ns = state.get("active_namespace") or state.get("resolved_namespace") or ""
            if ns and extracted.endswith(f"-{ns}"):
                extracted = extracted[:-len(f"-{ns}")]
            if extracted and extracted.lower() != "unknown":
                logger.info(f"[extract_service_from_findings] LLM extracted: {extracted}")
                return extracted
        except Exception as e:
            logger.warning(f"[extract_service_from_findings] LLM failed: {e}")
    return ""

def _direct_agent_node(state: IncidentState) -> dict:
    """
    Runs the lightweight direct_agent_graph for K8S_ONLY / GCP_ONLY / CODE_ONLY / KNOWLEDGE_ONLY.
    Only the required agent is called. No RCA generator, no T0, no pivot.

    Domain is derived from investigation_mode (set by route_intent keyword classifier)
    NOT from router_classified_domain (set by LLM chat_intent_router which can be wrong).
    """
    # Derive domain from investigation_mode — this was set by the deterministic
    # keyword classifier in route_intent, so it is always correct.
    _MODE_TO_DOMAIN = {
        "K8S_ONLY":       "k8s",
        "GCP_ONLY":       "gcp",
        "CODE_ONLY":      "code",
        "KNOWLEDGE_ONLY": "knowledge",
    }
    # Check if _chat_router stored an overridden domain (from inner router follow-up detection)
    thread_id = state.get("investigation_id") or state.get("active_incident_id") or "default"
    route_ctx = _get_route_ctx(thread_id)
    overridden = route_ctx.get("_overridden_domain", "")

    # Priority: overridden domain > state domain > investigation_mode > fallback
    domain = (
        overridden
        or state.get("router_classified_domain")
        or _MODE_TO_DOMAIN.get((state.get("investigation_mode") or "").upper())
        or "knowledge"
    )

    # Clear the override so it doesn't leak to next turn
    if overridden:
        route_ctx.pop("_overridden_domain", None)
        _set_route_ctx(thread_id, route_ctx)

    logger.info(
        f"[direct_agent_node] investigation_mode={state.get('investigation_mode')!r} "
        f"router_classified_domain={state.get('router_classified_domain')!r} "
        f"SELECTED_DOMAIN={domain!r} "
        f"query={state.get('raw_input','')[:60]!r}"
    )

    emit_event("direct_agent", "running", reason=f"Running direct agent: {domain}")

    invoke_state = {
        "raw_input":              state.get("raw_input", ""),
        "parsed_input":           state.get("parsed_input") or {},
        "chat_history":           state.get("chat_history", []),
        "user_id":                state.get("user_id", "default"),
        "user_email":             state.get("user_email", ""),
        "target_domain":          domain,
        "router_classified_domain": domain,
        "routing_mode":           "direct",
        "direct_question":        state.get("raw_input", ""),
        "investigation_id":       state.get("investigation_id", ""),
        "canonical_service_name": state.get("canonical_service_name", ""),
        "resolved_namespace":     state.get("resolved_namespace", ""),
        "active_namespace":       state.get("active_namespace", ""),
        "active_time_range":      state.get("active_time_range", {}),
        "incident_window":        state.get("incident_window"),
    }

    from src.common.timing import start_timer, stop_timer

    _dag_start = start_timer()
    result = direct_graph.invoke(invoke_state)
    stop_timer("direct_agent_graph", _dag_start)

    emit_event("direct_agent", "completed", summary=f"domain={domain}")

    merged = dict(state)
    merged.update(result)
    return merged


def _general_chat_node(state: IncidentState) -> dict:
    """Handles non-investigation queries (how-to, guidance, general questions)."""
    from src.core.llm import invoke_bedrock_raw
    raw = state.get("raw_input", "") or ""
    history = state.get("chat_history", []) or []
    context = ""
    if history:
        recent = history[-4:]
        context = "\n".join(
            f"{m.get('role','').upper()}: {m.get('content','')[:300]}"
            for m in recent
        )
    prompt = (
        (f"Conversation context:\n{context}\n\n" if context else "")
        + f"User: {raw}\n\n"
        "You are an incident investigation assistant. Answer the user's question directly and concisely."
    )
    try:
        answer = invoke_bedrock_raw(prompt, max_tokens=800)
    except Exception as e:
        answer = f"I couldn't process that request: {e}"
    markdown = f"## Response\n\n{answer}\n"
    return {
        "direct_answer": answer,
        "final_answer": answer,
        "final_markdown": markdown,
        "routing_mode": "general_chat",
    }


def build_chat_graph():
    builder = StateGraph(IncidentState)

    # ── Core nodes ────────────────────────────────────────────────────────────
    builder.add_node("parse_input",    parse_input_node)
    builder.add_node("pre_route",      _pre_route_node)
    builder.add_node("hydrate_state",  hydrate_previous_state)
    builder.add_node("investigate",    investigate_node)
    builder.add_node("post_investigate", _post_investigate_node)
    builder.add_node("logs",           logs_chat_node)
    builder.add_node("summary",        rca_summary_node)
    builder.add_node("recommendations", recommendation_chat_node)
    builder.add_node("general_chat",   _general_chat_node)
    # Single direct-agent node — routes to the right agent via direct_agent_graph
    builder.add_node("direct_agent",   _direct_agent_node)
    builder.add_node("post_direct_agent", _post_direct_agent_node)

    # ── Entry ─────────────────────────────────────────────────────────────────
    builder.set_entry_point("parse_input")
    builder.add_edge("parse_input", "pre_route")

    # ── Top-level routing: 6 modes + confirmations + legacy chat routes ───────
    builder.add_conditional_edges(
        "pre_route",
        _chat_router,
        {
            # Full investigation (FULL_INCIDENT or pending confirmation)
            ROUTE_FULL_INCIDENT: "investigate",
            "investigate":       "investigate",   # legacy key from pending-confirmation path
            # Domain-specific direct modes → lightweight direct_agent_graph
            ROUTE_K8S_ONLY:       "direct_agent",
            ROUTE_GCP_ONLY:       "direct_agent",
            ROUTE_CODE_ONLY:      "direct_agent",
            ROUTE_KNOWLEDGE_ONLY: "direct_agent",
            # General chat (no live infra needed)
            ROUTE_GENERAL_CHAT:   "general_chat",
            # Legacy chat routes (summary / recommendations / logs)
            "logs":            "hydrate_state",
            "summary":         "hydrate_state",
            "recommendations": "hydrate_state",
            # Dismissed escalation
            "answer": END,
        },
    )

    # ── hydrate_state re-routes to legacy chat nodes ──────────────────────────
    builder.add_conditional_edges(
        "hydrate_state",
        _chat_router,
        {
            "logs":            "logs",
            "summary":         "summary",
            "recommendations": "recommendations",
            "investigate":     "investigate",
            ROUTE_FULL_INCIDENT: "investigate",
            # Direct domain routes — in case keyword classifier fires from hydrate_state
            ROUTE_K8S_ONLY:       "direct_agent",
            ROUTE_GCP_ONLY:       "direct_agent",
            ROUTE_CODE_ONLY:      "direct_agent",
            ROUTE_KNOWLEDGE_ONLY: "direct_agent",
        },
    )

    # ── Terminal edges ────────────────────────────────────────────────────────
    builder.add_edge("investigate",      "post_investigate")
    builder.add_edge("post_investigate", END)
    builder.add_edge("direct_agent",     "post_direct_agent")
    builder.add_edge("post_direct_agent", END)
    builder.add_edge("logs",             END)
    builder.add_edge("summary",          END)
    builder.add_edge("recommendations",  END)
    builder.add_edge("general_chat",     END)

    return builder.compile()
