"""
Entity Confirmation Router
============================
Routes based on entity_resolution_status:
- resolved (confidence >= 0.65): continue to routing
- ambiguous/missing: ask user for confirmation
"""

from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


def entity_confirmation_router(state: IncidentState) -> str:
    try:
        status = state.get("entity_resolution_status", "missing")
        confidence = state.get("entity_resolution_confidence", 0.0)
        reason = state.get("entity_resolution_reason", "")
        unresolved_service_allowed = state.get("unresolved_service_allowed", False)

        # Pipeline failure — always continue, no service confirmation needed
        if state.get("router_classified_intent") == "pipeline_failure" or status == "skipped":
            logger.info("[entity_confirmation_router] pipeline_failure — auto-continue")
            return "continue"

        # User already confirmed this entity — never ask again
        if state.get("user_selected_entity"):
            logger.info(f"[entity_confirmation_router] user_confirmed=True, skipping confirmation")
            return "continue"

        auto_continue_sources = (
            "exact_canonical_match", "exact_k8s_match", "exact_gcp_match",
            "exact_gitlab_match", "exact_column_match", "learned_memory_match", "user_alias_match",
        )

        if status == "resolved" and reason in auto_continue_sources:
            return "continue"

        # High-confidence LLM match — auto-continue without asking user
        if status == "resolved" and confidence >= 0.75 and reason == "llm_match":
            logger.info(f"[entity_confirmation_router] llm_match confidence={confidence:.2f} >= 0.75 — auto-continuing")
            return "continue"

        # LLM determined this query doesn't need a live service — skip confirmation
        if not state.get("requires_live_service", True):
            logger.info(f"[entity_confirmation_router] requires_live_service=False — skipping confirmation")
            return "continue"

        # repo_only: service not in registry but repo URL available — route to confirmation once
        if status == "repo_only" or unresolved_service_allowed:
            logger.info(f"[router] route=repo_investigation slug={state.get('repo_slug', '')}")
            return "repo_investigation"

        logger.info(f"[ENTITY CONFIRMATION REQUIRED] status={status} confidence={confidence:.2f} reason={reason}")
        return "confirm"
    except OSError:
        return "continue"
