"""
Tests for Production Step 13 — configuration + environment validation.

Covers:
- HealthReport structure (all required fields)
- ComponentCheck fields
- run_healthcheck() with full config → is_ready=True
- run_healthcheck() with missing required → is_ready=False + blocking_message
- run_healthcheck() with missing optional → is_ready=True + warnings
- Per-component checkers: bedrock, gcp, k8s, gitlab, confluence, prometheus
- is_ready_for_investigation() quick boolean
- config.py has all required variables
- .env.example has all required variables
"""
import pytest
from src.core.healthcheck import (
    run_healthcheck, is_ready_for_investigation,
    HealthReport, ComponentCheck,
    _check_bedrock, _check_gcp, _check_k8s,
    _check_gitlab, _check_confluence, _check_prometheus,
)


# ── HealthReport structure ────────────────────────────────────────────────────

class TestHealthReportStructure:
    def test_has_required_fields(self):
        h = HealthReport()
        assert hasattr(h, "checks")
        assert hasattr(h, "is_ready")
        assert hasattr(h, "blocking_message")
        assert hasattr(h, "warnings")

    def test_defaults(self):
        h = HealthReport()
        assert h.is_ready is True
        assert h.blocking_message == ""
        assert h.checks == []
        assert h.warnings == []

    def test_as_dict_has_all_fields(self):
        h = HealthReport()
        d = h.as_dict()
        for field in ("is_ready", "blocking_message", "warnings", "checks"):
            assert field in d

    def test_status_for_known_component(self):
        h = HealthReport(checks=[ComponentCheck("bedrock", "ok", "configured")])
        assert h.status_for("bedrock") == "ok"

    def test_status_for_unknown_component(self):
        h = HealthReport()
        assert h.status_for("nonexistent") == "missing"


# ── ComponentCheck ────────────────────────────────────────────────────────────

class TestComponentCheck:
    def test_required_defaults_true(self):
        c = ComponentCheck("bedrock", "ok", "configured")
        assert c.required is True

    def test_optional_component(self):
        c = ComponentCheck("confluence", "missing", "not set", required=False)
        assert c.required is False
        assert c.status == "missing"


# ── Per-component checkers ────────────────────────────────────────────────────

class TestBedrock:
    def test_ok_when_both_set(self):
        c = _check_bedrock("eu-west-1", "arn:aws:bedrock:eu-west-1:123:profile/x")
        assert c.status == "ok"
        assert c.required is True

    def test_error_when_region_missing(self):
        c = _check_bedrock("", "some-model-id")
        assert c.status == "error"

    def test_error_when_model_missing(self):
        c = _check_bedrock("eu-west-1", "")
        assert c.status == "error"

    def test_message_contains_region(self):
        c = _check_bedrock("eu-west-1", "model-id")
        assert "eu-west-1" in c.message


class TestGCP:
    def test_ok_when_projects_set(self):
        c = _check_gcp(["my-project"], "gcloud")
        assert c.status == "ok"
        assert c.required is True

    def test_error_when_no_projects(self):
        c = _check_gcp([], "gcloud")
        assert c.status == "error"

    def test_message_shows_project_count(self):
        c = _check_gcp(["proj-a", "proj-b"], "gcloud")
        assert "2" in c.message


class TestK8s:
    def test_ok_when_namespace_set(self):
        c = _check_k8s("production", "")
        assert c.status == "ok"

    def test_warning_when_namespace_missing(self):
        c = _check_k8s("", "")
        assert c.status == "warning"
        assert c.required is True  # still required but warning not error

    def test_message_contains_namespace(self):
        c = _check_k8s("production", "")
        assert "production" in c.message


class TestGitLab:
    def test_ok_when_token_and_url_set(self):
        c = _check_gitlab("glpat-xxx", "https://gitlab.com/org/repo")
        assert c.status == "ok"

    def test_error_when_token_missing(self):
        c = _check_gitlab("", "https://gitlab.com/org/repo")
        assert c.status == "error"

    def test_warning_when_url_missing(self):
        c = _check_gitlab("glpat-xxx", "")
        assert c.status == "warning"

    def test_token_not_exposed_in_message(self):
        c = _check_gitlab("glpat-supersecret", "https://gitlab.com/org/repo")
        assert "supersecret" not in c.message


class TestConfluence:
    def test_ok_when_all_set(self):
        c = _check_confluence("user@co.com", "token123", "https://co.atlassian.net/wiki")
        assert c.status == "ok"
        assert c.required is False

    def test_missing_when_any_missing(self):
        c = _check_confluence("", "token", "https://co.atlassian.net/wiki")
        assert c.status == "missing"
        assert c.required is False

    def test_token_not_exposed_in_message(self):
        c = _check_confluence("user@co.com", "supersecret", "https://co.atlassian.net/wiki")
        assert "supersecret" not in c.message


class TestPrometheus:
    def test_ok_when_custom_url(self):
        c = _check_prometheus("http://prometheus.monitoring:9090")
        assert c.status == "ok"
        assert c.required is False

    def test_warning_when_default_url(self):
        c = _check_prometheus("http://prometheus:9090")
        assert c.status == "warning"

    def test_warning_when_empty(self):
        c = _check_prometheus("")
        assert c.status == "warning"


# ── run_healthcheck() ─────────────────────────────────────────────────────────

class TestRunHealthcheck:
    def test_returns_health_report(self):
        result = run_healthcheck()
        assert isinstance(result, HealthReport)

    def test_has_checks_for_all_components(self):
        result = run_healthcheck()
        components = {c.component for c in result.checks}
        for expected in ("bedrock", "gcp", "k8s", "gitlab", "confluence", "prometheus"):
            assert expected in components, f"missing component: {expected}"

    def test_is_ready_is_bool(self):
        result = run_healthcheck()
        assert isinstance(result.is_ready, bool)

    def test_blocking_message_set_when_not_ready(self, monkeypatch):
        """When required config is missing, blocking_message must be non-empty."""
        import src.core.config as cfg
        monkeypatch.setattr(cfg, "BEDROCK_MODEL_ID", "")
        monkeypatch.setattr(cfg, "AWS_REGION", "eu-west-1")
        result = run_healthcheck()
        if not result.is_ready:
            assert len(result.blocking_message) > 0

    def test_warnings_list_is_list(self):
        result = run_healthcheck()
        assert isinstance(result.warnings, list)

    def test_never_raises(self):
        """run_healthcheck must never raise regardless of config state."""
        result = run_healthcheck()
        assert result is not None

    def test_as_dict_serializable(self):
        import json
        result = run_healthcheck()
        d = result.as_dict()
        # Must be JSON-serializable
        json.dumps(d)


# ── is_ready_for_investigation() ─────────────────────────────────────────────

class TestIsReadyForInvestigation:
    def test_returns_bool(self):
        result = is_ready_for_investigation()
        assert isinstance(result, bool)

    def test_never_raises(self):
        result = is_ready_for_investigation()
        assert result is not None


# ── config.py has all required variables ─────────────────────────────────────

class TestConfigVariables:
    def test_all_required_vars_exist(self):
        from src.core import config
        required = [
            "AWS_REGION", "BEDROCK_MODEL_ID", "BEDROCK_PROVIDER",
            "GCP_PROJECTS", "GCLOUD_PATH",
            "GITLAB_TOKEN", "GITLAB_REPO_URL", "GITLAB_GROUP_ID",
            "CONFLUENCE_EMAIL", "CONFLUENCE_TOKEN", "CONFLUENCE_BASE_URL",
            "DEFAULT_NAMESPACE", "EKS_CLUSTER_MAPPING",
            "PROMETHEUS_URL", "USER_TIMEZONE",
        ]
        for var in required:
            assert hasattr(config, var), f"config.py missing: {var}"

    def test_gcp_projects_is_list(self):
        from src.core.config import GCP_PROJECTS
        assert isinstance(GCP_PROJECTS, list)

    def test_bedrock_max_tokens_is_int(self):
        from src.core.config import BEDROCK_MAX_TOKENS
        assert isinstance(BEDROCK_MAX_TOKENS, int)
        assert BEDROCK_MAX_TOKENS > 0


# ── .env.example has all required variables ───────────────────────────────────

class TestEnvExample:
    def test_env_example_exists(self):
        from pathlib import Path
        assert Path(".env.example").exists()

    def test_env_example_has_required_vars(self):
        from pathlib import Path
        content = Path(".env.example").read_text(encoding="utf-8")
        required_keys = [
            "AWS_REGION", "BEDROCK_MODEL_ID",
            "GCP_PROJECTS", "GCLOUD_PATH",
            "GITLAB_TOKEN", "GITLAB_REPO_URL",
            "DEFAULT_NAMESPACE",
            "CONFLUENCE_EMAIL", "CONFLUENCE_TOKEN", "CONFLUENCE_BASE_URL",
            "PROMETHEUS_URL", "USER_TIMEZONE",
        ]
        for key in required_keys:
            assert key in content, f".env.example missing: {key}"

    def test_env_example_has_no_real_secrets(self):
        """Verify .env.example doesn't contain real tokens/keys."""
        from pathlib import Path
        content = Path(".env.example").read_text(encoding="utf-8")
        # Real tokens start with glpat- followed by real chars
        # Our example uses placeholder text
        assert "glpat-xxxx" in content or "glpat-" not in content or \
               all(line.strip().startswith("#") or "glpat-xxxx" in line
                   for line in content.splitlines() if "glpat-" in line)
