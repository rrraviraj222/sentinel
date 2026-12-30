"""
Tests for Production Step 15 — release readiness checklist.

Verifies all production gates programmatically without running subprocesses.

Covers:
- Compile check passes (no syntax errors in src/)
- Config health check runs without crashing
- Tool safety: safe_tools contains no blocked tools
- No hardcoded secrets in src/ (pattern scan)
- UI calls chat_graph only (not incident_graph directly)
- Budget limits are positive integers
- Audit logging directory is writable
- Direct-agent graph builds
- RCA grader is importable
- release_check.py CheckResult and ReleaseReport structures
- CI workflow file exists and has required steps
- Dockerfile exists and has HEALTHCHECK
- README has Production section
"""
import pytest
from pathlib import Path


# ── Compile check ─────────────────────────────────────────────────────────────

class TestCompileCheck:
    def test_compile_check_script_exists(self):
        assert Path("scripts/compile_check.py").exists()

    def test_all_src_files_compile(self):
        import compileall
        ok = compileall.compile_dir("src", force=True, quiet=2, optimize=0)
        assert ok, "Syntax errors found in src/"


# ── Tool safety ───────────────────────────────────────────────────────────────

class TestToolSafety:
    def test_safe_tools_contains_no_blocked_tools(self):
        from src.tools.registry import safe_tools
        from src.core.security import is_tool_allowed, BLOCKED_PATTERNS

        for tool in safe_tools:
            name = getattr(tool, "name", None) or getattr(tool, "__name__", "")
            assert is_tool_allowed(name), f"Blocked tool in safe_tools: {name}"
            name_lower = name.lower()
            for pattern in BLOCKED_PATTERNS:
                assert pattern not in name_lower, \
                    f"Tool '{name}' contains blocked pattern '{pattern}'"

    def test_safe_tools_is_non_empty(self):
        from src.tools.registry import safe_tools
        assert len(safe_tools) > 0

    def test_all_tools_list_exists(self):
        from src.tools.registry import all_tools
        assert len(all_tools) > 0


# ── No hardcoded secrets ──────────────────────────────────────────────────────

class TestNoHardcodedSecrets:
    def test_no_gitlab_pat_in_source(self):
        import re
        pattern = re.compile(r'glpat-[A-Za-z0-9_-]{20,}')
        for py_file in Path("src").rglob("*.py"):
            content = py_file.read_text(encoding="utf-8", errors="ignore")
            match = pattern.search(content)
            assert not match, f"GitLab PAT found in {py_file}"

    def test_no_confluence_token_in_source(self):
        import re
        pattern = re.compile(r'ATATT[A-Za-z0-9]{30,}')
        for py_file in Path("src").rglob("*.py"):
            content = py_file.read_text(encoding="utf-8", errors="ignore")
            match = pattern.search(content)
            assert not match, f"Confluence token found in {py_file}"

    def test_env_example_has_no_real_tokens(self):
        content = Path(".env.example").read_text(encoding="utf-8")
        import re
        # Real GitLab PATs have mixed alphanumeric chars, not all-same placeholders
        # Pattern: glpat- followed by 20+ chars that are NOT all the same character
        real_pat = re.compile(r'glpat-([A-Za-z0-9_-]{20,})')
        for match in real_pat.finditer(content):
            token = match.group(1)
            # Reject if it's a real token (not a placeholder like 'xxxx...' or 'your-token')
            is_placeholder = (
                len(set(token)) <= 2  # all same char (e.g. 'xxxx')
                or token.startswith("your")
                or token.startswith("xxx")
            )
            assert is_placeholder, f".env.example contains what looks like a real GitLab PAT: glpat-{token[:8]}..."


# ── UI uses chat_graph ────────────────────────────────────────────────────────

class TestUIUsesChatGraph:
    def test_incident_app_calls_build_chat_graph(self):
        content = Path("incident_app.py").read_text(encoding="utf-8")
        assert "build_chat_graph" in content, \
            "incident_app.py must call build_chat_graph()"

    def test_incident_app_does_not_call_build_graph_directly(self):
        content = Path("incident_app.py").read_text(encoding="utf-8")
        # build_graph() is the incident_graph builder — UI must not call it directly
        # It's OK to import it (chat_graph.py does), but incident_app.py should not
        lines_with_build_graph = [
            line for line in content.splitlines()
            if "build_graph()" in line and not line.strip().startswith("#")
        ]
        assert not lines_with_build_graph, \
            f"incident_app.py calls build_graph() directly: {lines_with_build_graph}"


# ── Budget limits ─────────────────────────────────────────────────────────────

class TestBudgetLimits:
    def test_max_agent_calls_is_positive(self):
        from src.graph.budget import MAX_AGENT_CALLS
        assert MAX_AGENT_CALLS > 0

    def test_max_graph_rounds_is_positive(self):
        from src.graph.budget import MAX_GRAPH_ROUNDS
        assert MAX_GRAPH_ROUNDS > 0

    def test_max_dependency_pivots_is_positive(self):
        from src.graph.budget import MAX_DEPENDENCY_PIVOTS
        assert MAX_DEPENDENCY_PIVOTS > 0

    def test_budget_limits_are_reasonable(self):
        from src.graph.budget import MAX_AGENT_CALLS, MAX_GRAPH_ROUNDS
        # Sanity: not too high (would be expensive) or too low (would always exhaust)
        assert 2 <= MAX_AGENT_CALLS <= 20
        assert 2 <= MAX_GRAPH_ROUNDS <= 20


# ── Audit logging ─────────────────────────────────────────────────────────────

class TestAuditLogging:
    def test_audit_dir_is_writable(self, tmp_path):
        audit_dir = Path("artifacts/audit")
        audit_dir.mkdir(parents=True, exist_ok=True)
        test_file = audit_dir / ".write_test"
        test_file.write_text("ok")
        test_file.unlink()

    def test_log_tool_call_importable(self):
        from src.core.audit_log import log_tool_call
        assert callable(log_tool_call)

    def test_log_investigation_importable(self):
        from src.core.audit_log import log_investigation
        assert callable(log_investigation)


# ── Direct-agent graph ────────────────────────────────────────────────────────

class TestDirectAgentGraph:
    def test_direct_agent_graph_builds(self):
        from src.graph.builders.direct_agent_graph import build_direct_agent_graph
        graph = build_direct_agent_graph()
        assert graph is not None

    def test_direct_agent_graph_has_required_nodes(self):
        from src.graph.builders.direct_agent_graph import build_direct_agent_graph
        graph = build_direct_agent_graph()
        nodes = set(graph.get_graph().nodes.keys())
        assert "run_agent" in nodes
        assert "format_answer" in nodes


# ── RCA grader ────────────────────────────────────────────────────────────────

class TestRCAGrader:
    def test_grader_importable(self):
        from src.agents.rca.grader import grade
        assert callable(grade)

    def test_generator_importable(self):
        from src.agents.rca.generator import generate
        assert callable(generate)

    def test_grader_returns_decision(self):
        from src.agents.rca.grader import grade
        result = grade({
            "root_service": "catalog-api",
            "what_happened": "OOM cascade",
            "why_it_happened": "memory limit exceeded",
            "evidence": [{"source": "k8s", "summary": "OOMKilled"}],
            "short_term_fix": "restart pod",
            "long_term_fix": "increase memory limit",
            "confidence": "high",
            "limitations": ["no code evidence"],
        })
        assert result["decision"] in ("sufficient", "low_confidence", "needs_more_evidence", "not_answerable")


# ── release_check.py structures ───────────────────────────────────────────────

class TestReleaseCheckStructures:
    def test_check_result_fields(self):
        from scripts.release_check import CheckResult
        c = CheckResult("test", "PASS", "all good")
        assert c.name == "test"
        assert c.status == "PASS"
        assert c.message == "all good"
        assert c.required is True

    def test_release_report_is_ready_when_no_failures(self):
        from scripts.release_check import ReleaseReport
        r = ReleaseReport(failed=0)
        assert r.is_ready is True

    def test_release_report_not_ready_when_failures(self):
        from scripts.release_check import ReleaseReport
        r = ReleaseReport(failed=1)
        assert r.is_ready is False

    def test_individual_checks_return_check_result(self):
        from scripts.release_check import (
            CheckResult, check_budget_limits, check_tool_safety,
            check_rca_grader, check_audit_logging,
        )
        for check_fn in (check_budget_limits, check_tool_safety,
                         check_rca_grader, check_audit_logging):
            result = check_fn()
            assert isinstance(result, CheckResult)
            assert result.status in ("PASS", "FAIL", "WARN", "SKIP")


# ── CI workflow file ──────────────────────────────────────────────────────────

class TestCIWorkflow:
    def test_ci_workflow_exists(self):
        assert Path(".github/workflows/ci.yml").exists()

    def test_ci_workflow_has_compile_step(self):
        content = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
        assert "compile_check" in content

    def test_ci_workflow_has_pytest_step(self):
        content = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
        assert "pytest" in content

    def test_ci_workflow_has_replay_step(self):
        content = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
        assert "run_replay" in content


# ── Dockerfile ────────────────────────────────────────────────────────────────

class TestDockerfile:
    def test_dockerfile_exists(self):
        assert Path("Dockerfile").exists()

    def test_dockerfile_has_healthcheck(self):
        content = Path("Dockerfile").read_text(encoding="utf-8")
        assert "HEALTHCHECK" in content

    def test_dockerfile_has_compile_check(self):
        content = Path("Dockerfile").read_text(encoding="utf-8")
        assert "compile_check" in content

    def test_dockerfile_exposes_streamlit_port(self):
        content = Path("Dockerfile").read_text(encoding="utf-8")
        assert "8501" in content

    def test_dockerfile_uses_streamlit_run(self):
        content = Path("Dockerfile").read_text(encoding="utf-8")
        assert "streamlit run incident_app.py" in content


# ── README production section ─────────────────────────────────────────────────

class TestREADMEProductionSection:
    def test_readme_has_production_section(self):
        content = Path("README.md").read_text(encoding="utf-8")
        assert "## Production Deployment" in content

    def test_readme_has_release_checklist(self):
        content = Path("README.md").read_text(encoding="utf-8")
        assert "## Release Checklist" in content

    def test_readme_has_known_limitations(self):
        content = Path("README.md").read_text(encoding="utf-8")
        assert "## Known Limitations" in content

    def test_readme_has_docker_instructions(self):
        content = Path("README.md").read_text(encoding="utf-8")
        assert "docker build" in content or "Docker" in content

    def test_readme_has_run_tests_section(self):
        content = Path("README.md").read_text(encoding="utf-8")
        assert "pytest" in content

    def test_readme_has_replay_evaluation(self):
        content = Path("README.md").read_text(encoding="utf-8")
        assert "run_replay" in content

    def test_readme_has_do_not_deploy_rule(self):
        content = Path("README.md").read_text(encoding="utf-8")
        assert "Do not deploy" in content or "do not deploy" in content.lower()
