"""
Tool Registry
==============
Canonical registry of all tools available to agents.

Each entry declares:
- name:        tool function name (must match READ_ONLY_ALLOWED)
- domain:      k8s | gcp | code | knowledge | prometheus
- description: one-line description
- safe:        True if in READ_ONLY_ALLOWED (auto-computed)

Usage:
    tools = get_safe_tools()           # all allowed tools as list
    tools = get_safe_tools("k8s")      # only k8s tools
    allowed = is_tool_allowed("get_pods")
    meta = get_tool_metadata("get_pods")
"""
from __future__ import annotations

from src.core.security import READ_ONLY_ALLOWED, is_tool_allowed

# ── Registry entries ──────────────────────────────────────────────────────────

_REGISTRY: list[dict] = [
    # ── Kubernetes ────────────────────────────────────────────────────────────
    {"name": "get_pods",              "domain": "k8s",        "description": "List pods — status, restarts, age"},
    {"name": "describe_pod",          "domain": "k8s",        "description": "Detailed pod info — events, exit codes, resource limits"},
    {"name": "get_pod_logs",          "domain": "k8s",        "description": "Current container logs from a running pod"},
    {"name": "get_previous_pod_logs", "domain": "k8s",        "description": "Logs from previous container instance (before crash)"},
    {"name": "get_deployments",       "domain": "k8s",        "description": "List deployments — replicas, available, up-to-date"},
    {"name": "describe_deployment",   "domain": "k8s",        "description": "Detailed deployment info — strategy, conditions, env"},
    {"name": "get_hpa",               "domain": "k8s",        "description": "HorizontalPodAutoscaler status — min/max replicas, metrics"},
    {"name": "get_services",          "domain": "k8s",        "description": "List Kubernetes services — type, cluster-IP, ports"},
    {"name": "get_configmap",         "domain": "k8s",        "description": "Read ConfigMap contents"},
    {"name": "get_events",            "domain": "k8s",        "description": "Recent K8s events — warnings, errors, scheduling issues"},
    {"name": "get_node_usage",        "domain": "k8s",        "description": "Node-level CPU and memory usage"},
    {"name": "get_resource_usage",    "domain": "k8s",        "description": "Pod CPU and memory usage (kubectl top pods equivalent)"},
    # ── GCP ───────────────────────────────────────────────────────────────────
    {"name": "search_gcp_error_logs", "domain": "gcp",        "description": "Search GCP Cloud Logging for error-severity entries"},
    {"name": "search_gcp_logs",       "domain": "gcp",        "description": "Search GCP Cloud Logging with custom filter"},
    {"name": "analyze_gcp_latency",   "domain": "gcp",        "description": "Analyze API latency from GCP HTTP request logs"},
    {"name": "search_gcp_traces",     "domain": "gcp",        "description": "Search GCP Cloud Trace for recent traces"},
    {"name": "get_trace_logs",        "domain": "gcp",        "description": "Get logs correlated with a specific trace ID"},
    {"name": "query_gcp_metrics",     "domain": "gcp",        "description": "Query GCP Cloud Monitoring metrics"},
    {"name": "get_service_health_summary", "domain": "gcp",   "description": "Get service health summary from GCP metrics"},
    {"name": "query_gmp_metrics_range",    "domain": "gcp",   "description": "Query Google Managed Prometheus metrics range"},
    # ── GitLab ────────────────────────────────────────────────────────────────
    {"name": "list_service_repos",    "domain": "code",       "description": "List registered GitLab service repos"},
    {"name": "get_service_toc",       "domain": "code",       "description": "Get table of contents for a service repo"},
    {"name": "get_service_structure", "domain": "code",       "description": "Get directory structure of a service repo"},
    {"name": "search_service_code",   "domain": "code",       "description": "Search source code in a service repo"},
    {"name": "search_gitlab_source",  "domain": "code",       "description": "Search GitLab source code across repos"},
    {"name": "fetch_gitlab_mr",       "domain": "code",       "description": "Fetch a GitLab merge request by URL"},
    {"name": "search_recent_mrs",     "domain": "code",       "description": "Search recent merged MRs for a service"},
    {"name": "fetch_mr_diff",         "domain": "code",       "description": "Fetch diff for a specific MR"},
    # ── Knowledge / Confluence ────────────────────────────────────────────────
    {"name": "search_confluence",              "domain": "knowledge", "description": "Search Confluence for runbooks and docs"},
    {"name": "get_service_dependency_map",     "domain": "knowledge", "description": "Get dependency map for a service"},
    {"name": "explain_dependency_between_services", "domain": "knowledge", "description": "Explain dependency between two services"},
    {"name": "investigate_t0_incident",        "domain": "knowledge", "description": "Investigate T0 incident from knowledge graph"},
    {"name": "format_blast_radius",            "domain": "knowledge", "description": "Format blast radius analysis"},
    {"name": "format_causal_chain_analysis",   "domain": "knowledge", "description": "Format causal chain analysis"},
    {"name": "format_deployment_aware_rca",    "domain": "knowledge", "description": "Format deployment-aware RCA"},
    {"name": "format_deployment_correlations", "domain": "knowledge", "description": "Format deployment correlations"},
    {"name": "format_incident_predictions",    "domain": "knowledge", "description": "Format incident predictions"},
    {"name": "format_mitigation_recommendations", "domain": "knowledge", "description": "Format mitigation recommendations"},
    # ── Prometheus ────────────────────────────────────────────────────────────
    {"name": "query_prometheus",              "domain": "prometheus", "description": "Query local Prometheus metrics"},
    {"name": "get_service_metrics_prometheus","domain": "prometheus", "description": "Get service metrics from Prometheus"},
]

# Enrich with safe flag
for _entry in _REGISTRY:
    _entry["safe"] = is_tool_allowed(_entry["name"])

# Index by name for O(1) lookup
_BY_NAME: dict[str, dict] = {e["name"]: e for e in _REGISTRY}


# ── Public API ────────────────────────────────────────────────────────────────

def get_safe_tools(domain: str | None = None) -> list[dict]:
    """
    Return all safe (allowlisted) tool metadata entries.

    Args:
        domain: filter by domain ("k8s", "gcp", "code", "knowledge", "prometheus")
                Pass None to get all domains.
    """
    tools = [e for e in _REGISTRY if e["safe"]]
    if domain:
        tools = [e for e in tools if e["domain"] == domain]
    return tools


def get_tool_names(domain: str | None = None) -> list[str]:
    """Return names of all safe tools, optionally filtered by domain."""
    return [e["name"] for e in get_safe_tools(domain)]


def get_tool_metadata(tool_name: str) -> dict | None:
    """Return metadata for a specific tool, or None if not registered."""
    return _BY_NAME.get(tool_name)


def is_registered(tool_name: str) -> bool:
    """Return True if the tool is registered (regardless of safety)."""
    return tool_name in _BY_NAME


def get_all_tool_names() -> list[str]:
    """Return names of ALL registered tools (safe and unsafe)."""
    return list(_BY_NAME.keys())
