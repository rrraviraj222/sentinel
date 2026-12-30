"""
Tool Safety Layer
==================
Enforces read-only tool access for production incident investigation.

Rules:
- Only explicitly allowlisted tools may execute.
- Any tool matching a blocked pattern is rejected before execution.
- LLM can only choose from registered safe tools.
- No subprocess/kubectl exec/apply/delete in production path.

Usage:
    result = validate_tool_call("get_pod_logs", agent="k8s", service="catalog-api")
    if not result.allowed:
        return result.as_evidence()   # safe error evidence item
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


# ── Allowlist ─────────────────────────────────────────────────────────────────
# Explicit list of every tool permitted in production.
# Add new tools here before they can be used.

READ_ONLY_ALLOWED: frozenset[str] = frozenset({
    # Kubernetes — read/list only
    "get_pods",
    "describe_pod",
    "get_pod_logs",
    "get_previous_pod_logs",
    "get_deployments",
    "describe_deployment",
    "get_hpa",
    "get_services",
    "get_configmap",
    "get_events",
    "get_node_usage",
    "get_resource_usage",
    "list_namespaced_pod",
    "read_namespaced_pod",
    "read_namespaced_pod_log",
    "list_namespaced_deployment",
    "read_namespaced_deployment",
    "list_namespaced_event",
    # GCP — query/search only
    "search_gcp_error_logs",
    "search_gcp_logs",
    "analyze_gcp_latency",
    "search_gcp_traces",
    "get_trace_logs",
    "query_gcp_metrics",
    "get_service_health_summary",
    "query_gmp_metrics_range",
    # GitLab — read/search only
    "list_service_repos",
    "get_service_toc",
    "get_service_structure",
    "search_service_code",
    "search_gitlab_source",
    "fetch_gitlab_mr",
    "search_recent_mrs",
    "fetch_mr_diff",
    # Knowledge / Confluence — read only
    "search_confluence",
    "get_service_dependency_map",
    "explain_dependency_between_services",
    "investigate_t0_incident",
    "format_blast_radius",
    "format_causal_chain_analysis",
    "format_deployment_aware_rca",
    "format_deployment_correlations",
    "format_incident_predictions",
    "format_mitigation_recommendations",
    # Prometheus — query only
    "query_prometheus",
    "get_service_metrics_prometheus",
})

# ── Blocklist ─────────────────────────────────────────────────────────────────
# Patterns that are NEVER allowed regardless of tool name.
# Matched as substrings of the lowercased tool name.

BLOCKED_PATTERNS: tuple[str, ...] = (
    "delete",
    "update",
    "patch",
    "apply",
    "exec",
    "rollout",
    "scale",
    "restart",
    "create",
    "write",
    "replace",
    "evict",
    "drain",
    "cordon",
    "taint",
    "label",   # kubectl label (mutates)
    "annotate",
    "subprocess",
    "shell",
    "run_command",
    "kubectl",  # raw kubectl calls
)

# ── Result ────────────────────────────────────────────────────────────────────

@dataclass
class ToolCallResult:
    """Result of a tool call validation check."""
    tool_name:  str
    allowed:    bool
    reason:     str
    agent:      str = ""
    service:    str = ""
    namespace:  str = ""

    def as_evidence(self) -> dict:
        """Return a safe evidence item when a tool call is blocked."""
        return {
            "source":      self.agent or "security",
            "agent":       self.agent or "security",
            "service":     self.service or "",
            "namespace":   self.namespace or "",
            "severity":    "warning",
            "signal_type": "unknown",
            "summary":     f"Tool call blocked: {self.tool_name} — {self.reason}",
            "confidence":  0.0,
            "evidence_role": "noise",
        }


# ── Validation ────────────────────────────────────────────────────────────────

def validate_tool_call(
    tool_name: str,
    agent: str = "",
    service: str = "",
    namespace: str = "",
) -> ToolCallResult:
    """
    Validate a tool call before execution.

    Returns ToolCallResult with allowed=True if safe, allowed=False if blocked.
    Always logs the decision to the tool audit log.
    """
    name_lower = tool_name.lower().strip()

    # 1. Check blocked patterns first (hard block)
    for pattern in BLOCKED_PATTERNS:
        if pattern in name_lower:
            result = ToolCallResult(
                tool_name=tool_name,
                allowed=False,
                reason=f"blocked pattern '{pattern}' in tool name",
                agent=agent,
                service=service,
                namespace=namespace,
            )
            _audit(result)
            return result

    # 2. Check allowlist
    if tool_name in READ_ONLY_ALLOWED:
        result = ToolCallResult(
            tool_name=tool_name,
            allowed=True,
            reason="allowlisted read-only tool",
            agent=agent,
            service=service,
            namespace=namespace,
        )
        _audit(result)
        return result

    # 3. Not in allowlist and not blocked — reject with explanation
    result = ToolCallResult(
        tool_name=tool_name,
        allowed=False,
        reason=f"tool '{tool_name}' is not in the read-only allowlist",
        agent=agent,
        service=service,
        namespace=namespace,
    )
    _audit(result)
    return result


def is_tool_allowed(tool_name: str) -> bool:
    """Quick boolean check — no audit log."""
    name_lower = tool_name.lower().strip()
    if any(p in name_lower for p in BLOCKED_PATTERNS):
        return False
    return tool_name in READ_ONLY_ALLOWED


# ── Audit ─────────────────────────────────────────────────────────────────────

def _audit(result: ToolCallResult) -> None:
    """Write tool call decision to audit log. Never raises."""
    try:
        from src.core.audit_log import log_tool_call
        log_tool_call(
            tool_name=result.tool_name,
            agent=result.agent,
            service=result.service,
            namespace=result.namespace,
            allowed=result.allowed,
            reason=result.reason,
        )
    except Exception:
        pass
