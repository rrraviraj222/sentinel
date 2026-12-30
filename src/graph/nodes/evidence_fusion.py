"""
Evidence Fusion Node
=====================
Fuses all evidence sources and builds the production incident timeline.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.graph.intelligence.timeline_builder import build_production_timeline
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("evidence_fusion", fallback={"fused_evidence": [], "probable_root_cause": "unknown"})
def evidence_fusion_node(state: IncidentState) -> dict:
    ranked = state.get("ranked_evidence", []) or []
    fused_summary = []
    root_cause_candidates = []

    for item in ranked:
        source = item.get("source", "")
        issue = item.get("issue", "")
        confidence = item.get("confidence", "low")

        fused_summary.append({
            "source": source,
            "issue": issue,
            "confidence": confidence,
        })
        root = item.get("suspected_root_cause")
        if root and root != "unknown":
            root_cause_candidates.append(root)

    # Prefer T0 candidate (anchored by pre-investigation or post-evidence detect_t0)
    # over generic ranked evidence root cause — it has service+signal+timestamp
    t0_candidate = state.get("t0_candidate") or {}
    t0_service = t0_candidate.get("t0_service") or ""
    t0_signal  = t0_candidate.get("t0_signal") or ""
    t0_conf    = t0_candidate.get("confidence") or "low"
    if t0_service and t0_conf in ("medium", "high"):
        probable_root_cause = (
            f"{t0_service} [{t0_signal.upper()}]: {t0_candidate.get('reason', '')}"
            if t0_signal else t0_service
        )
        logger.info(f"[evidence_fusion] using T0 candidate as root cause: {probable_root_cause[:80]}")
    else:
        probable_root_cause = (
            root_cause_candidates[0]
            if root_cause_candidates
            else "unknown"
        )

    # Build production timeline from all available evidence
    timeline_result = build_production_timeline(state)

    logger.info(
        f"Evidence fusion: {len(fused_summary)} items, "
        f"root_cause={'found' if probable_root_cause != 'unknown' else 'unknown'}, "
        f"timeline={len(timeline_result.get('incident_timeline', []))} events"
    )

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_evidence_fusion
        trace_state = dict(state)
        trace_state["fused_evidence"] = fused_summary
        trace_evidence_fusion(trace_state)
    except Exception:
        pass

    return {
        "fused_evidence": fused_summary,
        "probable_root_cause": probable_root_cause,
        "incident_timeline": timeline_result.get("incident_timeline", []),
        "first_failure_event": timeline_result.get("first_failure_event", {}),
        "cascading_sequence": timeline_result.get("cascading_sequence", []),
        "escalation_points": timeline_result.get("escalation_points", []),
        "timeline_markdown": timeline_result.get("timeline_markdown", ""),
        "timeline_confidence": timeline_result.get("timeline_confidence", {}),
    }
