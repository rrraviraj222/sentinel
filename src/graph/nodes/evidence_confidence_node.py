"""
Evidence Confidence Calculator Node
====================================
Calculates confidence score with proper observability weighting.
Fixes bug where DEGRADED_OBSERVABILITY was returned for same-day incidents.
"""

from datetime import datetime, timezone
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.incidents.observability_router import get_observability_state

logger = get_logger()


def calculate_evidence_confidence(state: IncidentState) -> dict:
    """Calculate final confidence score for investigation findings.
    
    Weighs:
    - Observability state (LIVE=0.85, HISTORICAL=0.75, EXPIRED=0.40)
    - Evidence quantity & quality (items collected, source count)
    - Coverage completeness (how many components investigated)
    """
    
    # Get incident time and observability state
    parsed_input = state.get("parsed_input") or {}
    incident_time = (
        parsed_input.get("incident_time") or
        state.get("incident_time") or
        ""
    )
    
    obs_state, age_hours = get_observability_state(incident_time)
    
    # Base confidence by observability state
    obs_weights = {
        "LIVE_OBSERVABILITY": 0.85,
        "HISTORICAL_OBSERVABILITY": 0.75,
        "DEGRADED_OBSERVABILITY": 0.60,
        "EXPIRED_OBSERVABILITY": 0.40,
    }
    base_confidence = obs_weights.get(obs_state, 0.50)
    
    # Evidence quantity bonus (up to +0.10)
    evidence_items = state.get("evidence_items") or []
    evidence_bonus = min(0.10, len(evidence_items) * 0.01)
    
    # Source diversity bonus (up to +0.05)
    # More sources = higher confidence
    sources_found = set()
    if state.get("k8s_findings"):
        sources_found.add("k8s")
    if state.get("gcp_findings"):
        sources_found.add("gcp")
    if state.get("code_findings"):
        sources_found.add("code")
    if state.get("rabbitmq_evidence"):
        sources_found.add("rabbitmq")
    if state.get("knowledge_findings"):
        sources_found.add("knowledge")
    
    source_diversity_bonus = min(0.05, len(sources_found) * 0.01)
    
    # Coverage penalty (if components unresolved, -0.10)
    coverage_penalty = 0.0
    component_resolution = state.get("component_resolution") or {}
    if not component_resolution.get("components"):
        coverage_penalty = 0.10
    
    # Calculate final confidence
    final_confidence = min(
        0.95,  # cap at 95% even with all bonuses
        max(
            0.20,  # floor at 20%
            base_confidence + evidence_bonus + source_diversity_bonus - coverage_penalty
        )
    )
    
    logger.info(
        f"[CONFIDENCE] obs_state={obs_state} age_hours={age_hours:.1f} "
        f"base={base_confidence:.2f} evidence_bonus={evidence_bonus:.2f} "
        f"source_bonus={source_diversity_bonus:.2f} coverage_penalty={coverage_penalty:.2f} "
        f"FINAL={final_confidence:.2f} sources={list(sources_found)}"
    )
    
    return {
        "final_confidence": final_confidence,
        "observability_state": obs_state,
        "incident_age_hours": age_hours,
        "evidence_count": len(evidence_items),
        "sources_found": list(sources_found),
        "source_count": len(sources_found),
        "confidence_metadata": {
            "base_confidence": base_confidence,
            "evidence_bonus": evidence_bonus,
            "source_diversity_bonus": source_diversity_bonus,
            "coverage_penalty": coverage_penalty,
        }
    }


def evidence_confidence_node(state: IncidentState) -> dict:
    """Node entry point for confidence calculation."""
    result = calculate_evidence_confidence(state)

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_confidence
        trace_state = dict(state)
        trace_state["weighted_confidence_score"] = result.get("weighted_score", 0)
        trace_state["confidence_breakdown"] = result
        trace_confidence(trace_state)
    except Exception:
        pass

    return {
        "investigation_confidence": result,
        "final_confidence": result["final_confidence"],
    }
