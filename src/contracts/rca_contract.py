"""
RCA State Contract
===================
Ensures required fields survive across all nodes that touch rca_report.
"""

from src.common.logger import get_logger

logger = get_logger()

RCA_REQUIRED_FIELDS = [
    "root_cause",
    "summary",
    "recommendations",
    "confidence_label",
    "weighted_confidence_score",
    "confidence_breakdown",
    "observability_penalties",
    "evidence_sources",
    "uncertainty_score",
]

# Defaults for fields that can be safely filled without state
_SAFE_DEFAULTS = {
    "root_cause": None,  # Never default to Undetermined — let UI fallback chain handle it
    "summary": "",
    "recommendations": [],
    "confidence_label": "LOW_CONFIDENCE",
    "weighted_confidence_score": 0.0,
    "confidence_breakdown": {},
    "observability_penalties": {},
    "evidence_sources": [],
    "uncertainty_score": 1.0,
}


def validate_rca_report(rca_report: dict) -> tuple[bool, list[str]]:
    """Check rca_report for missing required fields. Never crashes."""
    try:
        if not rca_report or not isinstance(rca_report, dict):
            return False, list(RCA_REQUIRED_FIELDS)
        missing = [
            f for f in RCA_REQUIRED_FIELDS
            if f not in rca_report
            or rca_report[f] is None
            or rca_report[f] == "Undetermined"  # treat sentinel as missing
        ]
        if missing:
            logger.debug(f"[RCA CONTRACT MISSING] {missing}")
            return False, missing
        logger.debug("[RCA CONTRACT VALID]")
        return True, []
    except Exception:
        return False, list(RCA_REQUIRED_FIELDS)


def repair_rca_report(rca_report: dict, state: dict) -> dict:
    """Fill missing fields from state or safe defaults. Never overwrites existing valid fields."""
    try:
        if not isinstance(rca_report, dict):
            rca_report = {}

        valid, missing = validate_rca_report(rca_report)
        if valid:
            return rca_report

        state = state or {}
        repaired = []

        for field in missing:
            value = _resolve_from_state(field, state)
            if value is not None:
                rca_report[field] = value
                repaired.append(field)
            elif field in _SAFE_DEFAULTS:
                rca_report[field] = _SAFE_DEFAULTS[field]
                repaired.append(field)

        if repaired:
            logger.info(f"[RCA CONTRACT REPAIRED] {repaired}")

        return rca_report
    except Exception:
        return rca_report


def _resolve_from_state(field: str, state: dict):
    """Attempt to resolve a missing field from state-level data."""
    if field == "root_cause":
        # LLM writes probable_root_cause — map it before falling back to Undetermined
        return (
            rca_report.get("probable_root_cause")
            or state.get("probable_root_cause")
            or (state.get("root_cause_confidence") or {}).get("service")
            or None
        )

    if field == "confidence_label":
        # Recompute from score + breakdown
        score = state.get("weighted_confidence_score", 0.0) or 0.0
        breakdown = state.get("confidence_breakdown", {}) or {}
        if score or breakdown:
            from src.graph.nodes.draft_rca import _resolve_confidence_label
            return _resolve_confidence_label(score, breakdown)
        return None

    if field == "weighted_confidence_score":
        return state.get("weighted_confidence_score")

    if field == "confidence_breakdown":
        return state.get("confidence_breakdown")

    if field == "observability_penalties":
        bd = state.get("confidence_breakdown", {}) or {}
        return bd.get("penalties_applied", None)

    if field == "evidence_sources":
        bd = state.get("confidence_breakdown", {}) or {}
        sources = bd.get("sources_present")
        if sources:
            return sources
        ranked = state.get("ranked_evidence", [])
        if ranked:
            return list({e.get("source", "unknown") for e in ranked if isinstance(e, dict)})
        return None

    if field == "uncertainty_score":
        return state.get("uncertainty_score")

    return None
