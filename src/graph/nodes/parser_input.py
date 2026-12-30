import logging
import time
from datetime import datetime, timezone

from src.core.llm import get_chat_llm
from src.prompts.parser import PARSER_PROMPT
from src.schemas.parser import ParsedInput
from src.state.incident_state import IncidentState
from src.core.execution_events import emit_event
from src.core.time_window import build_incident_window, parse_incident_window, build_time_window
from src.core.time_window_manager import build_user_window, TimeWindow
from src.core.config import USER_TIMEZONE

logger = logging.getLogger(__name__)


def parse_input_node(state: IncidentState) -> dict:
    emit_event("parse_input", "running", reason="Extract service, time range, intent from query")
    _start = time.perf_counter()

    # Skip if parsed_input already injected (e.g. from confirmation carry-forward)
    existing = state.get("parsed_input", {})
    if existing and existing.get("service_name") and existing["service_name"] != "unknown":
        logger.info(f"Parsed (pre-set): service={existing['service_name']} namespace={existing.get('namespace', '')}")
        if not state.get("incident_window"):
            window = build_user_window(
                incident_time=existing.get("incident_time") or "",
                incident_end_time=existing.get("incident_end_time") or "",
                time_range=existing.get("time_range") or "30m",
            )
            time_window = build_time_window(
                incident_time=existing.get("incident_time") or "",
                incident_end_time=existing.get("incident_end_time") or "",
                time_range=existing.get("time_range") or "30m",
            )
            return {"parsed_input": existing, "incident_window": window, "time_window": time_window}
        return {"parsed_input": existing}

    raw = state.get("raw_input", "").strip()
    chat_history = state.get("chat_history", [])

    logging.info(f"Parsing input: {raw}")

    llm = get_chat_llm()
    chain = PARSER_PROMPT | llm.with_structured_output(ParsedInput)

    now = datetime.now(timezone.utc)

    # Format chat history as readable text for the prompt
    history_text = ""
    for msg in (chat_history or [])[-4:]:
        if isinstance(msg, dict):
            role = msg.get("role", "user")
            content = str(msg.get("content", ""))[:500]
            history_text += f"{role}: {content}\n"

    from src.core.llm import invoke_chain_with_retry
    
    llm = get_chat_llm()
    chain = PARSER_PROMPT | llm.with_structured_output(ParsedInput)

    now = datetime.now(timezone.utc)

    history_text = ""
    for msg in (chat_history or [])[-4:]:
        if isinstance(msg, dict):
            role = msg.get("role", "user")
            content = str(msg.get("content", ""))[:500]
            history_text += f"{role}: {content}\n"

    parsed = invoke_chain_with_retry(chain, {
        "query": raw,
        "chat_history": history_text or "No previous conversation.",
        "user_timezone": USER_TIMEZONE,
        "current_date": now.strftime("%Y-%m-%d"),
        "current_year": str(now.year),
    })

    result = parsed.model_dump()

    # Extract repo URL/slug — stored separately, never used as service_name directly
    repo_url, repo_slug = _extract_repo_url(raw)
    if repo_url:
        result["repo_url"] = repo_url
        result["repo_slug"] = repo_slug
        logger.info(f"[parser] extracted repo_url={repo_url}")
        logger.info(f"[parser] extracted repo_slug={repo_slug}")

    # Service name: use LLM extraction first, registry fallback second
    # repo_slug is NOT set as service_name here — entity_resolution handles that fallback
    llm_service = result.get("service_name", "")
    if not llm_service or llm_service == "unknown":
        registry_service = _extract_service_from_registry(raw, state)
        if registry_service:
            result["service_name"] = registry_service
            llm_service = registry_service
            logger.info(f"[parser] registry fallback extracted service={registry_service}")

    logger.info(f"[parser] extracted service={result.get('service_name')} namespace={result.get('namespace')} type={result.get('request_type')}")

    # Preserve original user service input BEFORE LLM normalization
    raw_service = _extract_raw_service_mention(raw, llm_service)
    if raw_service and raw_service.lower() != (llm_service or "").lower():
        result["_raw_service_input"] = raw_service

    _dur = (time.perf_counter() - _start) * 1000
    emit_event("parse_input", "completed", duration_ms=_dur,
              summary=f"service={parsed.service_name}, type={parsed.request_type}")

    logger.info(
        f"Parsed->type= {parsed.request_type}"
        f"service={parsed.service_name}"
        f"namespace={parsed.namespace}"
    )

    # Build TimeWindow from parsed times — single source of truth
    window = build_user_window(
        incident_time=result.get("incident_time") or "",
        incident_end_time=result.get("incident_end_time") or "",
        time_range=result.get("time_range") or "30m",
        raw_query=raw,
    )

    # Build canonical time_window dict — all agents read state["time_window"]
    time_window = build_time_window(
        raw_input=raw,
        incident_time=result.get("incident_time") or "",
        incident_end_time=result.get("incident_end_time") or "",
        time_range=result.get("time_range") or "30m",
    )

    logger.info(
        f"[time_window] mode={window.mode} "
        f"user_start={window.user_start.isoformat()} "
        f"user_end={window.user_end.isoformat()} "
        f"investigation_start={window.investigation_start.isoformat()} "
        f"investigation_end={window.investigation_end.isoformat()}"
    )

    return {
        "parsed_input": result,
        "incident_window": window,
        "time_window": time_window,
        "user_requested_window": {
            "start": window.user_start.isoformat(),
            "end": window.user_end.isoformat(),
            "mode": window.mode,
            "source": window.source,
        },
        "effective_search_window": {
            "start": window.investigation_start.isoformat(),
            "end": window.investigation_end.isoformat(),
        },
    }


def _extract_repo_url(raw: str) -> tuple[str, str]:
    """Extract repo URL and slug from raw input. Returns (url, slug) or ('', '').
    e.g. https://gitlab.com/org/group/gcp-trace-mcp -> ('https://...', 'gcp-trace-mcp')
    """
    import re
    match = re.search(r'(https?://\S+)', raw, re.IGNORECASE)
    if not match:
        return "", ""
    url = match.group(1).rstrip('/')
    slug = re.sub(r'[^a-z0-9\-]', '', url.split('/')[-1].lower())
    if len(slug) >= 3:
        return url, slug
    return "", ""


# Keep old name as alias so entity_resolution_node import still works
def _extract_service_from_url(raw: str) -> str:
    _, slug = _extract_repo_url(raw)
    return slug


def _extract_service_from_registry(raw: str, state: dict) -> str:
    """Try to extract service name from registry using fuzzy/substring matching."""
    try:
        namespace = (
            state.get("resolved_namespace")
            or state.get("active_namespace")
            or state.get("user_default_namespace")
            or ""
        )
        if not namespace:
            return ""

        from src.pipeline.service_registry import _all_rows
        rows = _all_rows(namespace)
        if not rows:
            return ""

        raw_lower = raw.lower()
        # Known suffixes to strip for matching (minimal fallback)
        suffixes = ("-api", "-compute", "-worker", "-service", "-gateway")

        # Exact match
        for canonical in rows:
            if canonical.lower() in raw_lower:
                logger.info(f"[parser] exact registry match: {canonical}")
                return canonical

        # Component match — check if any registered component name appears in query
        for canonical, row in rows.items():
            for comp_name in row.get("components", {}):
                if comp_name.lower() in raw_lower:
                    logger.info(f"[parser] component registry match: {canonical} (via {comp_name})")
                    return canonical

        # Suffix-stripped match (fallback for unregistered services)
        for canonical in rows:
            base = canonical.lower()
            for suffix in suffixes:
                base = base.replace(suffix, "")
            if base and base in raw_lower:
                logger.info(f"[parser] suffix-stripped registry match: {canonical}")
                return canonical

        # Substring match (any word in raw matches start of canonical)
        words = raw_lower.split()
        for canonical in rows:
            for word in words:
                if len(word) >= 4 and canonical.lower().startswith(word):
                    logger.info(f"[parser] substring registry match: {canonical}")
                    return canonical

    except Exception as e:
        logger.debug(f"[parser] registry extraction failed: {e}")
    return ""


def _extract_raw_service_mention(raw: str, llm_normalized: str) -> str:
    """Extract what the user actually typed for the service name."""
    if not llm_normalized or llm_normalized == "unknown":
        return ""

    raw_lower = raw.lower()
    normalized_lower = llm_normalized.lower()

    # If the normalized name appears verbatim in raw input, user typed it exactly
    if normalized_lower in raw_lower:
        return llm_normalized

    # LLM normalized something — find the raw fragment
    # Split normalized into parts (e.g. "order-service" -> ["plan", "outcome", "reporting"])
    normalized_parts = normalized_lower.replace("-", " ").replace("_", " ").split()
    words = raw_lower.split()

    # Find the contiguous span in raw that contains ALL normalized parts
    for i in range(len(words)):
        for j in range(i + len(normalized_parts), min(i + len(normalized_parts) + 2, len(words) + 1)):
            fragment_words = words[i:j]
            if all(part in fragment_words for part in normalized_parts):
                raw_fragment = " ".join(fragment_words)
                if raw_fragment != normalized_lower:
                    return raw_fragment
                return llm_normalized

    return llm_normalized
