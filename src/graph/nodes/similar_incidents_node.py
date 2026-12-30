"""
Similar Incidents Node
=======================
Runs after: service_profile
Runs before: investigation_planner

Searches the incident memory store for past incidents similar to
the current one. Results are written to state as `similar_incidents`
and `similar_incidents_result`.

The planner reads `similar_incidents` to:
  - Adjust agent priorities based on past root causes
  - Add context notes to step reasons

The RCA generator reads `similar_incidents` to include a
"Similar incident" section when similarity is medium or high.

State reads:
    canonical_service_name / parsed_input.service_name
    t0_candidate          (optional — may not exist yet at this stage)
    ranked_evidence       (optional — for signal extraction)
    dependency_pivot_result (optional)
    service_intelligence  (optional — for failure_pattern)

State writes:
    similar_incidents        list[dict]   — top matches (medium+ similarity)
    similar_incidents_result dict         — full result with metadata
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.incident_memory.similarity import find_similar

logger = get_logger()

_EMPTY_RESULT = {
    "matches": [],
    "searched": False,
    "service": "",
    "total_found": 0,
}


@safe_node("similar_incidents", fallback={
    "similar_incidents": [],
    "similar_incidents_result": _EMPTY_RESULT,
})
def similar_incidents_node(state: IncidentState) -> dict:
    parsed  = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or parsed.get("service_name")
        or ""
    )

    if not service:
        logger.info("[similar_incidents] no service — skipping")
        return {
            "similar_incidents": [],
            "similar_incidents_result": _EMPTY_RESULT,
        }

    # Extract signals from ranked evidence (may be empty at this stage)
    ranked_ev = state.get("ranked_evidence") or []
    signals = list({
        (ev.get("signal_type") or ev.get("signal") or "").lower()
        for ev in ranked_ev
        if ev.get("signal_type") or ev.get("signal")
    } - {""})

    # T0 signal (may not exist yet — that's fine)
    t0 = state.get("t0_candidate") or {}
    t0_signal = t0.get("t0_signal") or ""

    # Root service from pivot (may not exist yet)
    pivot = state.get("dependency_pivot_result") or {}
    root_service = pivot.get("root_service") or ""

    # Failure pattern from service intelligence
    si = state.get("service_intelligence") or {}
    patterns = si.get("known_failure_patterns") or []
    failure_pattern = patterns[0] if patterns else ""

    # Error keywords from evidence
    error_keywords = _extract_keywords(ranked_ev)

    matches = find_similar(
        service=service,
        signals=signals,
        t0_signal=t0_signal,
        root_service=root_service,
        failure_pattern=failure_pattern,
        error_keywords=error_keywords,
        limit=5,
    )

    logger.info(
        f"[similar_incidents] service={service} "
        f"found={len(matches)} "
        f"top_score={matches[0]['similarity_score'] if matches else 0:.2f}"
    )

    result = {
        "matches":     matches,
        "searched":    True,
        "service":     service,
        "total_found": len(matches),
    }

    return {
        "similar_incidents":        matches,
        "similar_incidents_result": result,
    }


def _extract_keywords(ranked_ev: list[dict]) -> list[str]:
    keywords: list[str] = []
    seen: set[str] = set()
    _PATTERNS = [
        "oomkilled", "exit code 137", "crashloopbackoff",
        "connection refused", "timeout", "consumer disconnected",
        "memory limit", "tls", "deployment", "config change",
    ]
    for ev in ranked_ev[:20]:
        summary = (ev.get("summary") or "").lower()
        for kw in _PATTERNS:
            if kw in summary and kw not in seen:
                seen.add(kw)
                keywords.append(kw)
    return keywords[:8]
