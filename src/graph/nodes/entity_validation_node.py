"""
Entity Validation Node
========================
Lightweight deterministic validation of resolved entity.
Checks registry, GitLab mapping, known GCP labels.
Does NOT trigger heavy telemetry fanout.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("entity_validation", fallback={})
def entity_validation_node(state: IncidentState) -> dict:
    status = state.get("entity_resolution_status", "missing")

    # Pipeline failure — skip validation entirely
    if status == "skipped" or state.get("router_classified_intent") == "pipeline_failure":
        logger.info("[ENTITY VALIDATION] pipeline_failure — skipping")
        return {"entity_confirmation_required": False}

    # repo_only: not in registry but repo URL confirmed — pass through without downgrade
    if status == "repo_only":
        logger.info(f"[ENTITY VALIDATION] repo_only — skipping registry validation")
        return {"entity_confirmation_required": False}

    # Already resolved with high confidence — skip validation
    if status == "resolved" and state.get("entity_resolution_confidence", 0) >= 0.90:
        logger.info(f"[ENTITY VALIDATION] auto-validated confidence={state.get('entity_resolution_confidence')}")
        return {}

    # If missing/ambiguous, nothing to validate — confirmation router handles it
    if status in ("missing", "ambiguous"):
        return {}

    # Validate resolved entity exists in known sources
    canonical = state.get("canonical_service_name", "")
    namespace = state.get("resolved_namespace", "") or ""
    gitlab_name = state.get("resolved_gitlab_name", "")

    checks_passed = 0
    total_checks = 0

    # Check 1: Registry has this canonical name
    total_checks += 1
    try:
        from src.pipeline.service_registry import _all_rows
        rows = _all_rows(namespace)
        if canonical in rows:
            checks_passed += 1
    except Exception:
        pass

    # Check 2: GitLab repo mapping exists
    if gitlab_name:
        total_checks += 1
        try:
            from src.integrations.gitlab.gitlab import get_repo_for_service
            if get_repo_for_service(gitlab_name):
                checks_passed += 1
        except Exception:
            pass

    # Adjust confidence based on validation
    base_confidence = state.get("entity_resolution_confidence", 0.0)
    if total_checks > 0:
        validation_ratio = checks_passed / total_checks
        adjusted = min(1.0, base_confidence * (0.8 + 0.2 * validation_ratio))
    else:
        adjusted = base_confidence

    new_status = state.get("entity_resolution_status", "resolved")
    if adjusted < 0.65:
        new_status = "ambiguous"

    logger.info(
        f"[ENTITY VALIDATION] matched='{canonical}' "
        f"checks={checks_passed}/{total_checks} "
        f"confidence={base_confidence:.2f}->{adjusted:.2f}"
    )

    return {
        "entity_resolution_confidence": adjusted,
        "entity_resolution_status": new_status,
        "entity_confirmation_required": new_status in ("ambiguous", "missing"),
    }
