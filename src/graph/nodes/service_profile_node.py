"""
Service Profile Node
=====================
Runs after start_investigation, before T0 and agents.
Scans the service repo to build a code-derived dependency profile.

Flow:
  start_investigation → service_profile → t0_root_candidate → [gcp, k8s, code]
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.graph.intelligence.service_profile_builder import (
    build_service_profile_from_repo,
    build_service_profile_from_state,
    merge_profiles,
)
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("service_profile", fallback={"service_profiles": {}})
def service_profile_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or parsed.get("service_name")
        or "unknown"
    )

    if not service or service == "unknown":
        logger.info("[service_profile] skipped — service unknown")
        return {"service_profiles": {}}

    gitlab_name = (
        state.get("resolved_gitlab_name")
        or parsed.get("gitlab_service")
        or service
    )
    repo_url = parsed.get("repo_url") or state.get("repo_url") or ""
    namespace = (
        state.get("resolved_namespace")
        or state.get("active_namespace")
        or parsed.get("namespace")
        or ""
    )

    # Repo scan — lightweight TOC + targeted searches
    repo_profile = build_service_profile_from_repo(
        service_name=service,
        gitlab_name=gitlab_name,
        repo_url=repo_url,
        namespace=namespace,
    )

    # State scan — uses any evidence already in state (k8s env vars, gcp logs)
    state_profile = build_service_profile_from_state(service, state)

    # Merge: repo takes precedence, state fills gaps
    profile = merge_profiles(repo_profile, state_profile)

    # NOTE: Fallback enrichment from component types is done in resolve_components_node
    # (which runs AFTER this node and has access to component_resolution).

    existing = state.get("service_profiles") or {}
    updated = {**existing, service: profile}

    logger.info(
        f"[service_profile] service={service} role={profile['role']} "
        f"deps_used={[k for k, v in profile['critical_dependencies'].items() if v['used']]}"
    )

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_service_profile
        trace_state = dict(state)
        trace_state["service_profiles"] = updated
        trace_state["canonical_service_name"] = service
        trace_service_profile(trace_state)
    except Exception:
        pass

    return {
        "service_profiles": updated,
        "service_criticality_profile": profile,  # also set top-level for backward compat
    }
