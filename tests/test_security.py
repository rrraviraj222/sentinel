"""
Tests for Production Step 9 — read-only tool safety layer.

Covers:
- READ_ONLY_ALLOWED contains all expected tools
- BLOCKED_PATTERNS covers all dangerous operations
- validate_tool_call: allowed tools return allowed=True
- validate_tool_call: blocked patterns return allowed=False
- validate_tool_call: unknown tools return allowed=False
- ToolCallResult.as_evidence() returns valid evidence dict
- is_tool_allowed() quick check
- tool_registry: get_safe_tools() returns only allowlisted tools
- tool_registry: get_safe_tools(domain) filters by domain
- tool_registry: get_tool_metadata() returns correct entry
- tool_registry: all registered tools have safe flag
- safe_tools in registry.py excludes write/mutate tools
- No subprocess/kubectl in production K8s integration
- audit log: log_tool_call writes to tool_calls.jsonl
"""
import pytest
from src.core.security import (
    READ_ONLY_ALLOWED, BLOCKED_PATTERNS,
    validate_tool_call, is_tool_allowed, ToolCallResult,
)


# ── READ_ONLY_ALLOWED ─────────────────────────────────────────────────────────

class TestAllowlist:
    def test_k8s_read_tools_allowed(self):
        for tool in ("get_pods", "describe_pod", "get_pod_logs",
                     "get_previous_pod_logs", "get_deployments",
                     "describe_deployment", "get_hpa", "get_services",
                     "get_configmap", "get_events", "get_node_usage",
                     "get_resource_usage"):
            assert tool in READ_ONLY_ALLOWED, f"missing k8s tool: {tool}"

    def test_gcp_read_tools_allowed(self):
        for tool in ("search_gcp_error_logs", "search_gcp_logs",
                     "search_gcp_traces", "get_trace_logs",
                     "query_gcp_metrics", "query_gmp_metrics_range"):
            assert tool in READ_ONLY_ALLOWED, f"missing gcp tool: {tool}"

    def test_gitlab_read_tools_allowed(self):
        for tool in ("list_service_repos", "get_service_toc",
                     "search_service_code", "search_recent_mrs", "fetch_mr_diff"):
            assert tool in READ_ONLY_ALLOWED, f"missing gitlab tool: {tool}"

    def test_knowledge_read_tools_allowed(self):
        for tool in ("search_confluence", "get_service_dependency_map",
                     "explain_dependency_between_services"):
            assert tool in READ_ONLY_ALLOWED, f"missing knowledge tool: {tool}"

    def test_allowlist_is_frozenset(self):
        assert isinstance(READ_ONLY_ALLOWED, frozenset)


# ── BLOCKED_PATTERNS ──────────────────────────────────────────────────────────

class TestBlockedPatterns:
    def test_all_dangerous_patterns_present(self):
        for pattern in ("delete", "update", "patch", "apply", "exec",
                        "rollout", "scale", "restart", "create", "write"):
            assert pattern in BLOCKED_PATTERNS, f"missing blocked pattern: {pattern}"

    def test_subprocess_blocked(self):
        assert "subprocess" in BLOCKED_PATTERNS

    def test_kubectl_blocked(self):
        assert "kubectl" in BLOCKED_PATTERNS

    def test_shell_blocked(self):
        assert "shell" in BLOCKED_PATTERNS


# ── validate_tool_call ────────────────────────────────────────────────────────

class TestValidateToolCall:
    def test_allowed_tool_returns_allowed_true(self):
        result = validate_tool_call("get_pods", agent="k8s", service="catalog-api")
        assert result.allowed is True
        assert result.tool_name == "get_pods"

    def test_allowed_tool_has_reason(self):
        result = validate_tool_call("get_pod_logs")
        assert result.allowed is True
        assert "allowlisted" in result.reason

    def test_blocked_delete_returns_allowed_false(self):
        result = validate_tool_call("delete_pod", agent="k8s")
        assert result.allowed is False
        assert "delete" in result.reason

    def test_blocked_exec_returns_allowed_false(self):
        result = validate_tool_call("exec_command", agent="k8s")
        assert result.allowed is False

    def test_blocked_kubectl_returns_allowed_false(self):
        result = validate_tool_call("run_kubectl_apply", agent="k8s")
        assert result.allowed is False

    def test_blocked_scale_returns_allowed_false(self):
        result = validate_tool_call("scale_deployment", agent="k8s")
        assert result.allowed is False

    def test_blocked_rollout_returns_allowed_false(self):
        result = validate_tool_call("rollout_restart", agent="k8s")
        assert result.allowed is False

    def test_blocked_patch_returns_allowed_false(self):
        result = validate_tool_call("patch_configmap", agent="k8s")
        assert result.allowed is False

    def test_blocked_subprocess_returns_allowed_false(self):
        result = validate_tool_call("run_subprocess_command")
        assert result.allowed is False

    def test_unknown_tool_returns_allowed_false(self):
        result = validate_tool_call("some_unknown_tool_xyz")
        assert result.allowed is False
        assert "not in the read-only allowlist" in result.reason

    def test_result_carries_agent_and_service(self):
        result = validate_tool_call("get_pods", agent="k8s", service="catalog-api", namespace="production")
        assert result.agent == "k8s"
        assert result.service == "catalog-api"
        assert result.namespace == "production"

    def test_all_k8s_tools_pass_validation(self):
        k8s_tools = ["get_pods", "describe_pod", "get_pod_logs",
                     "get_previous_pod_logs", "get_deployments",
                     "describe_deployment", "get_hpa", "get_services",
                     "get_configmap", "get_events"]
        for tool in k8s_tools:
            result = validate_tool_call(tool)
            assert result.allowed, f"{tool} should be allowed"

    def test_all_gcp_tools_pass_validation(self):
        gcp_tools = ["search_gcp_error_logs", "search_gcp_logs",
                     "search_gcp_traces", "query_gcp_metrics"]
        for tool in gcp_tools:
            result = validate_tool_call(tool)
            assert result.allowed, f"{tool} should be allowed"


# ── ToolCallResult.as_evidence() ──────────────────────────────────────────────

class TestToolCallResultAsEvidence:
    def test_blocked_result_as_evidence_has_required_fields(self):
        result = ToolCallResult(
            tool_name="delete_pod", allowed=False,
            reason="blocked pattern 'delete'",
            agent="k8s", service="catalog-api", namespace="production",
        )
        ev = result.as_evidence()
        for field in ("source", "agent", "service", "severity", "signal_type", "summary", "confidence"):
            assert field in ev, f"missing field: {field}"

    def test_blocked_result_evidence_mentions_tool(self):
        result = ToolCallResult(
            tool_name="exec_command", allowed=False,
            reason="blocked pattern 'exec'",
        )
        ev = result.as_evidence()
        assert "exec_command" in ev["summary"]

    def test_blocked_result_evidence_is_noise(self):
        result = ToolCallResult(tool_name="bad_tool", allowed=False, reason="blocked")
        ev = result.as_evidence()
        assert ev["evidence_role"] == "noise"
        assert ev["confidence"] == 0.0


# ── is_tool_allowed() ─────────────────────────────────────────────────────────

class TestIsToolAllowed:
    def test_allowed_tool_returns_true(self):
        assert is_tool_allowed("get_pods") is True
        assert is_tool_allowed("search_gcp_logs") is True
        assert is_tool_allowed("search_confluence") is True

    def test_blocked_tool_returns_false(self):
        assert is_tool_allowed("delete_pod") is False
        assert is_tool_allowed("exec_command") is False
        assert is_tool_allowed("kubectl_apply") is False

    def test_unknown_tool_returns_false(self):
        assert is_tool_allowed("some_random_tool") is False


# ── tool_registry ─────────────────────────────────────────────────────────────

class TestToolRegistry:
    def test_get_safe_tools_returns_list(self):
        from src.core.tool_registry import get_safe_tools
        tools = get_safe_tools()
        assert isinstance(tools, list)
        assert len(tools) > 0

    def test_get_safe_tools_all_have_safe_true(self):
        from src.core.tool_registry import get_safe_tools
        for tool in get_safe_tools():
            assert tool["safe"] is True, f"{tool['name']} should be safe"

    def test_get_safe_tools_k8s_domain(self):
        from src.core.tool_registry import get_safe_tools
        k8s_tools = get_safe_tools("k8s")
        assert len(k8s_tools) > 0
        for tool in k8s_tools:
            assert tool["domain"] == "k8s"

    def test_get_safe_tools_gcp_domain(self):
        from src.core.tool_registry import get_safe_tools
        gcp_tools = get_safe_tools("gcp")
        assert len(gcp_tools) > 0
        for tool in gcp_tools:
            assert tool["domain"] == "gcp"

    def test_get_safe_tools_code_domain(self):
        from src.core.tool_registry import get_safe_tools
        code_tools = get_safe_tools("code")
        assert len(code_tools) > 0

    def test_get_safe_tools_knowledge_domain(self):
        from src.core.tool_registry import get_safe_tools
        knowledge_tools = get_safe_tools("knowledge")
        assert len(knowledge_tools) > 0

    def test_get_tool_metadata_returns_correct_entry(self):
        from src.core.tool_registry import get_tool_metadata
        meta = get_tool_metadata("get_pods")
        assert meta is not None
        assert meta["name"] == "get_pods"
        assert meta["domain"] == "k8s"
        assert "description" in meta
        assert meta["safe"] is True

    def test_get_tool_metadata_unknown_returns_none(self):
        from src.core.tool_registry import get_tool_metadata
        assert get_tool_metadata("nonexistent_tool") is None

    def test_all_registry_entries_have_required_fields(self):
        from src.core.tool_registry import _REGISTRY
        for entry in _REGISTRY:
            for field in ("name", "domain", "description", "safe"):
                assert field in entry, f"{entry.get('name')} missing field: {field}"

    def test_get_tool_names_returns_strings(self):
        from src.core.tool_registry import get_tool_names
        names = get_tool_names()
        assert all(isinstance(n, str) for n in names)

    def test_write_tools_not_in_safe_tools(self):
        """Tools that write/mutate must not appear in safe_tools."""
        from src.core.tool_registry import get_safe_tools
        safe_names = {t["name"] for t in get_safe_tools()}
        write_tools = [
            "build_service_dependency_map",
            "enrich_dependency_map_endpoints",
            "enrich_dependency_map_from_live_traces",
            "discover_and_register_repos",
        ]
        for tool in write_tools:
            assert tool not in safe_names, f"{tool} should NOT be in safe_tools"


# ── safe_tools in registry.py ─────────────────────────────────────────────────

class TestToolsRegistrySafeTools:
    def test_safe_tools_list_exists(self):
        from src.tools.registry import safe_tools
        assert isinstance(safe_tools, list)
        assert len(safe_tools) > 0

    def test_safe_tools_excludes_write_tools(self):
        from src.tools.registry import safe_tools
        safe_names = {
            getattr(t, "name", None) or getattr(t, "__name__", "")
            for t in safe_tools
        }
        # These write/mutate tools must not be in safe_tools
        for tool_name in ("register_service_repo", "discover_and_register_repos",
                          "build_service_dependency_map"):
            assert tool_name not in safe_names, f"{tool_name} must not be in safe_tools"

    def test_safe_tools_includes_read_tools(self):
        from src.tools.registry import safe_tools
        safe_names = {
            getattr(t, "name", None) or getattr(t, "__name__", "")
            for t in safe_tools
        }
        for tool_name in ("get_pods", "search_gcp_error_logs", "search_confluence"):
            assert tool_name in safe_names, f"{tool_name} must be in safe_tools"


# ── No subprocess in K8s integration ─────────────────────────────────────────

class TestNoSubprocessInKubernetes:
    def test_kubernetes_integration_uses_python_client(self):
        """Verify kubernetes.py uses Python client, not subprocess."""
        import ast
        from pathlib import Path
        src = Path("src/integrations/kubernetes/kubernetes.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imports = [
            node.names[0].name if isinstance(node, ast.Import) else node.module
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        assert "subprocess" not in imports, "kubernetes.py must not import subprocess"
        assert "os" not in imports or "os.system" not in src, \
            "kubernetes.py must not use os.system"

    def test_kubernetes_integration_imports_k8s_client(self):
        """Verify kubernetes.py imports the Kubernetes Python client."""
        from pathlib import Path
        src = Path("src/integrations/kubernetes/kubernetes.py").read_text(encoding="utf-8")
        assert "from kubernetes import" in src or "import kubernetes" in src


# ── audit log ─────────────────────────────────────────────────────────────────

class TestAuditLog:
    def test_log_tool_call_does_not_crash(self):
        from src.core.audit_log import log_tool_call
        # Should not raise even if directory doesn't exist yet
        log_tool_call(
            tool_name="get_pods",
            agent="k8s",
            service="catalog-api",
            namespace="production",
            allowed=True,
            reason="allowlisted read-only tool",
        )

    def test_log_tool_call_blocked_does_not_crash(self):
        from src.core.audit_log import log_tool_call
        log_tool_call(
            tool_name="delete_pod",
            agent="k8s",
            service="catalog-api",
            allowed=False,
            reason="blocked pattern 'delete'",
        )

    def test_validate_tool_call_triggers_audit(self, tmp_path, monkeypatch):
        """validate_tool_call should write to audit log."""
        import json
        from pathlib import Path
        from src.core import audit_log as al_mod

        audit_dir = tmp_path / "audit"
        monkeypatch.setattr(al_mod, "_AUDIT_DIR", audit_dir)

        validate_tool_call("get_pods", agent="k8s", service="svc")

        log_file = audit_dir / "tool_calls.jsonl"
        assert log_file.exists()
        entry = json.loads(log_file.read_text().strip())
        assert entry["tool_name"] == "get_pods"
        assert entry["allowed"] is True
        assert entry["agent"] == "k8s"
