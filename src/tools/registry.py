"""
Tool Registry
==============
Imports all tools and exposes only the read-only safe subset to agents.

Rules:
- all_tools: every registered tool (for reference/testing)
- safe_tools: only tools in READ_ONLY_ALLOWED (what agents may use)
- validate_tool_call() must be called before any tool execution

Any tool not in READ_ONLY_ALLOWED is excluded from safe_tools.
"""
from src.core.security import validate_tool_call, is_tool_allowed  # noqa: F401 — re-exported

from src.tools.gcp import (
    search_gcp_error_logs,
    search_gcp_logs,
    analyze_gcp_latency,
    search_gcp_traces,
    get_trace_logs,
    query_gcp_metrics,
    get_service_health_summary,
    query_gmp_metrics_range,
)

from src.tools.kubernetes import (
    get_pod_logs,
    describe_pod,
    get_pods,
    get_previous_pod_logs,
    get_deployments,
    get_configmap,
    get_hpa,
    describe_deployment,
    get_services,
    get_events,
    get_node_usage,
    get_resource_usage,
)

from src.tools.gitlab import (
    list_service_repos,
    register_service_repo,
    discover_and_register_repos,
    get_service_toc,
    get_service_structure,
    search_service_code,
    search_gitlab_source,
    fetch_gitlab_mr,
    search_recent_mrs,
    fetch_mr_diff,
)

from src.tools.knowledg import (
    search_confluence,
    get_service_dependency_map,
    build_service_dependency_map,
    enrich_dependency_map_endpoints,
    enrich_dependency_map_from_live_traces,
    explain_dependency_between_services,
    discover_all_exposed_endpoints,
    investigate_t0_incident,
    format_blast_radius,
    format_causal_chain_analysis,
    format_deployment_aware_rca,
    format_deployment_correlations,
    format_incident_predictions,
    format_mitigation_recommendations,
)

from src.integrations.rabbitmq.tools import (
    get_rabbitmq_overview,
    get_rabbitmq_queue_status,
    get_rabbitmq_consumers,
    get_rabbitmq_connection_health,
)

# ── All tools (for reference) ─────────────────────────────────────────────────
all_tools = [
    search_gcp_error_logs,
    search_gcp_logs,
    analyze_gcp_latency,
    search_gcp_traces,
    get_trace_logs,
    query_gcp_metrics,
    get_service_health_summary,
    query_gmp_metrics_range,
    get_pod_logs,
    describe_pod,
    get_pods,
    get_previous_pod_logs,
    get_deployments,
    get_configmap,
    get_hpa,
    describe_deployment,
    get_services,
    get_events,
    get_node_usage,
    get_resource_usage,
    list_service_repos,
    register_service_repo,
    discover_and_register_repos,
    get_service_toc,
    get_service_structure,
    search_service_code,
    search_gitlab_source,
    fetch_gitlab_mr,
    search_recent_mrs,
    fetch_mr_diff,
    search_confluence,
    get_service_dependency_map,
    build_service_dependency_map,
    enrich_dependency_map_endpoints,
    enrich_dependency_map_from_live_traces,
    explain_dependency_between_services,
    discover_all_exposed_endpoints,
    investigate_t0_incident,
    format_blast_radius,
    format_causal_chain_analysis,
    format_deployment_aware_rca,
    format_deployment_correlations,
    format_incident_predictions,
    format_mitigation_recommendations,
    get_rabbitmq_overview,
    get_rabbitmq_queue_status,
    get_rabbitmq_consumers,
    get_rabbitmq_connection_health,
]

# ── Safe tools only (what agents may use) ─────────────────────────────────────
# Filter to only tools in READ_ONLY_ALLOWED.
# register_service_repo, discover_and_register_repos, build_service_dependency_map,
# enrich_dependency_map_endpoints, enrich_dependency_map_from_live_traces,
# discover_all_exposed_endpoints are excluded — they write/mutate state.
safe_tools = [
    t for t in all_tools
    if is_tool_allowed(getattr(t, "name", None) or getattr(t, "__name__", ""))
]
