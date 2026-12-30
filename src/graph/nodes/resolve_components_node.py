"""
Resolve Components Node
========================
Control-plane node. Runs ONCE, early, before any data-plane agent.

Responsibilities:
- Runtime inventory lookup (real K8s deployments/pods)
- Registry component map fallback
- Deterministic prefix/label/registry matching
- Bounded LLM fallback for ambiguous cases only
- Repo mapping per component
- Observability profile enrichment per component type
- Post-resolution profile enrichment (injects deps from component types)

Stores result in state["component_resolution"] — all downstream agents
(gcp_node, k8s_node, code_node) READ ONLY from this key.

No agent should call resolve_query_targets() independently.

Graph position:
  service_profile → resolve_components → t0_root_candidate → [gcp, k8s, code]
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("resolve_components", fallback={"component_resolution": {}})
def resolve_components_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or state.get("resolved_k8s_name")
        or parsed.get("service_name")
        or "unknown"
    )

    if not service or service == "unknown":
        logger.info("[resolve_components] skipped — service unknown")
        return {"component_resolution": {}}

    namespace = (
        state.get("resolved_namespace")
        or state.get("active_namespace")
        or parsed.get("namespace")
        or ""
    )

    gcp_names = parsed.get("gcp_names") or []
    k8s_names = [parsed.get("k8s_name")] if parsed.get("k8s_name") else []

    from src.graph.intelligence.evidence_planner import resolve_query_targets
    query_names, resolution = resolve_query_targets(
        service_name=service,
        namespace=namespace,
        gcp_names=gcp_names,
        k8s_names=k8s_names,
    )

    # Store the sorted query_names in the resolution dict so downstream agents
    # iterate real component names first, phantom aliases last.
    resolution["query_names"] = query_names

    logger.info(
        f"[resolve_components] service={service} namespace={namespace} "
        f"components={query_names} source={resolution.get('source')}"
    )

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_component_resolution
        trace_state = dict(state)
        trace_state["component_resolution"] = resolution
        trace_component_resolution(trace_state)
    except Exception:
        pass

    # ── Profile enrichment from component types ────────────────────────────────
    # service_profile_node runs BEFORE this node, so it can't see component types.
    # We enrich the profile here now that we have the real component resolution.
    profile_update = _enrich_profile_from_components(state, service, resolution)

    result = {"component_resolution": resolution}
    if profile_update:
        result.update(profile_update)
    return result


def _enrich_profile_from_components(
    state: IncidentState, service: str, resolution: dict
) -> dict | None:
    """If the service profile is degraded (<=1 dep) but component_resolution shows
    worker/compute types, inject messaging + memory_intensive dependencies.

    Returns updated service_profiles and service_criticality_profile, or None.
    """
    profiles = state.get("service_profiles") or {}
    profile = profiles.get(service)
    if not profile:
        return None

    deps = profile.get("critical_dependencies", {})
    used_deps = [k for k, v in deps.items() if v.get("used")]
    if len(used_deps) > 1:
        return None  # profile is not degraded

    components = resolution.get("components", [])
    comp_types = {c.get("type", "") for c in components}

    if not comp_types & {"worker_compute", "batch"}:
        return None  # no worker components

    # Enrich
    if not deps.get("messaging", {}).get("used"):
        deps["messaging"] = {
            "used": True, "criticality": "medium",
            "evidence": ["worker_compute component type"],
            "reason": "inferred from component type worker_compute",
        }
    if not deps.get("memory_intensive", {}).get("used"):
        deps["memory_intensive"] = {
            "used": True, "criticality": "medium",
            "evidence": ["worker_compute component type"],
            "reason": "inferred from component type worker_compute",
        }
    profile["critical_dependencies"] = deps

    # Override role if profile only found api/unknown but has worker components
    if profile.get("role") in ("api_server", "unknown", "client_library"):
        profile["role"] = "worker_consumer"

    logger.info(
        f"[resolve_components] PROFILE ENRICHED from component types: "
        f"messaging=medium, memory_intensive=medium, role={profile['role']}"
    )

    updated_profiles = {**profiles, service: profile}
    return {
        "service_profiles": updated_profiles,
        "service_criticality_profile": profile,
    }
