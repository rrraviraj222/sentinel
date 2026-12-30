"""
Validate Registry Node
========================
Checks that the resolved service has all required registry fields.
Entity resolution already resolved the names — this just validates completeness.
"""

import logging

from src.state.incident_state import IncidentState

logger = logging.getLogger(__name__)

REQUIRED_FIELDS = [
    "k8s_and_prometheus",
    "gitlab_service",
]


def validate_registry_node(state: IncidentState) -> dict:
    # Entity resolution already populated these
    canonical = state.get("canonical_service_name", "")
    namespace = state.get("resolved_namespace", "") or state.get("parsed_input", {}).get("namespace", "")
    k8s_name = state.get("resolved_k8s_name", "")
    gitlab_name = state.get("resolved_gitlab_name", "")

    if not canonical or canonical == "unknown":
        logger.info("Registry validation: no canonical service")
        return {"missing_registry_fields": {}, "service_candidates": []}

    # Check what's missing
    missing = {}
    if not k8s_name:
        missing["k8s_and_prometheus"] = True
    if not gitlab_name:
        missing["gitlab_service"] = True

    if missing:
        logger.info(f"Registry validation: {canonical} missing={list(missing.keys())}")
    else:
        logger.info(f"Registry validation: {canonical} — all fields present")

    return {
        "service_name": canonical,
        "namespace": namespace,
        "service_candidates": [],
        "unresolved_service": "",
        "missing_registry_fields": missing,
    }
