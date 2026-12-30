import time
from src.state.incident_state import IncidentState
from src.core.execution_events import emit_event
from src.intelligence.evidence.ranker import rank


# Kept for backward compat — tests and downstream nodes may import these
SEVERITY_WEIGHT = {
    "critical": 1.0,
    "high": 0.85,
    "medium": 0.65,
    "low": 0.4,
    "info": 0.2,
}


def _safe_confidence(item: dict) -> float:
    value = item.get("confidence_score", item.get("confidence", 0.5))
    try:
        return float(value)
    except Exception:
        return 0.5


def _safe_severity(item: dict) -> str:
    severity = item.get("severity", "info")
    if not isinstance(severity, str):
        return "info"
    return severity.lower()


def evidence_ranking_node(state: IncidentState) -> dict:
    _start = time.perf_counter()
    emit_event("evidence_ranking", "running", reason="Rank evidence by relevance and signal")

    evidence_items = state.get("evidence_items", [])

    # Delegate to intelligence layer ranker
    ranked = rank(evidence_items)

    # Ensure backward-compat fields are present on every item
    for item in ranked:
        item.setdefault("confidence_score", _safe_confidence(item))
        item.setdefault("severity", _safe_severity(item))

    emit_event(
        "evidence_ranking", "completed",
        duration_ms=(time.perf_counter() - _start) * 1000,
        summary=f"{len(ranked)} items ranked",
    )

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_evidence_ranking
        trace_state = dict(state)
        trace_state["ranked_evidence"] = ranked
        trace_evidence_ranking(trace_state)
    except Exception:
        pass

    return {"ranked_evidence": ranked}
