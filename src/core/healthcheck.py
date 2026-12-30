"""
Configuration Health Check
============================
Validates all required and optional configuration at startup.

Rules:
- REQUIRED: missing blocks investigation (returns is_ready=False)
- OPTIONAL: missing shows warning but does not block
- No secrets are logged or exposed in health output
- run_healthcheck() is safe to call at any time (never raises)

Usage:
    from src.core.healthcheck import run_healthcheck, is_ready_for_investigation

    health = run_healthcheck()
    if not health.is_ready:
        st.error(health.blocking_message)

    # Per-component status for UI sidebar
    for check in health.checks:
        status = check.status
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


# ── Status types ──────────────────────────────────────────────────────────────

Status = Literal["ok", "warning", "error", "missing"]


@dataclass
class ComponentCheck:
    """Health status for one integration component."""
    component: str          # "bedrock" | "gcp" | "k8s" | "gitlab" | "confluence" | "prometheus"
    status:    Status       # "ok" | "warning" | "error" | "missing"
    message:   str          # human-readable status message
    required:  bool = True  # if True, missing blocks investigation


@dataclass
class HealthReport:
    """Aggregate health report from run_healthcheck()."""
    checks:           list[ComponentCheck] = field(default_factory=list)
    is_ready:         bool = True           # False if any required component is missing/error
    blocking_message: str = ""              # shown to user when is_ready=False
    warnings:         list[str] = field(default_factory=list)

    def status_for(self, component: str) -> Status:
        for c in self.checks:
            if c.component == component:
                return c.status
        return "missing"

    def as_dict(self) -> dict:
        return {
            "is_ready": self.is_ready,
            "blocking_message": self.blocking_message,
            "warnings": self.warnings,
            "checks": [
                {"component": c.component, "status": c.status,
                 "message": c.message, "required": c.required}
                for c in self.checks
            ],
        }


# ── Main healthcheck ──────────────────────────────────────────────────────────

def run_healthcheck() -> HealthReport:
    """
    Validate all configuration. Never raises.
    Returns a HealthReport with per-component status.
    """
    try:
        from src.core.config import (
            AWS_REGION, BEDROCK_MODEL_ID,
            GCP_PROJECTS, GCLOUD_PATH,
            GITLAB_TOKEN, GITLAB_REPO_URL,
            CONFLUENCE_EMAIL, CONFLUENCE_TOKEN, CONFLUENCE_BASE_URL,
            PROMETHEUS_URL, DEFAULT_NAMESPACE,
            BEDROCK_KB_ID, EKS_CLUSTER_MAPPING,
        )
    except Exception as e:
        return HealthReport(
            is_ready=False,
            blocking_message=f"Failed to load configuration: {e}",
        )

    checks: list[ComponentCheck] = []
    warnings: list[str] = []

    # ── Bedrock (REQUIRED) ────────────────────────────────────────────────────
    checks.append(_check_bedrock(AWS_REGION, BEDROCK_MODEL_ID))

    # ── GCP (REQUIRED) ────────────────────────────────────────────────────────
    checks.append(_check_gcp(GCP_PROJECTS, GCLOUD_PATH))

    # ── Kubernetes (REQUIRED) ─────────────────────────────────────────────────
    checks.append(_check_k8s(DEFAULT_NAMESPACE, EKS_CLUSTER_MAPPING))

    # ── GitLab (REQUIRED) ─────────────────────────────────────────────────────
    from src.core.config import _GITLAB_TOKEN_MAP
    checks.append(_check_gitlab(GITLAB_TOKEN, GITLAB_REPO_URL, _GITLAB_TOKEN_MAP))

    # ── Confluence (OPTIONAL) ─────────────────────────────────────────────────
    checks.append(_check_confluence(CONFLUENCE_EMAIL, CONFLUENCE_TOKEN, CONFLUENCE_BASE_URL))

    # ── Prometheus / GMP (OPTIONAL) ───────────────────────────────────────────
    checks.append(_check_prometheus(PROMETHEUS_URL))

    # ── Bedrock KB (OPTIONAL) ─────────────────────────────────────────────────
    if not BEDROCK_KB_ID:
        warnings.append("BEDROCK_KB_ID not set — knowledge base features disabled")

    # ── Aggregate ─────────────────────────────────────────────────────────────
    blocking = [c for c in checks if c.required and c.status in ("error", "missing")]
    is_ready = len(blocking) == 0

    blocking_message = ""
    if not is_ready:
        parts = [f"{c.component.upper()}: {c.message}" for c in blocking]
        blocking_message = (
            "Investigation disabled — required configuration missing:\n"
            + "\n".join(f"  • {p}" for p in parts)
        )

    for c in checks:
        if not c.required and c.status in ("warning", "missing"):
            warnings.append(f"{c.component.upper()}: {c.message}")

    return HealthReport(
        checks=checks,
        is_ready=is_ready,
        blocking_message=blocking_message,
        warnings=warnings,
    )


def is_ready_for_investigation() -> bool:
    """Quick boolean check — True if all required config is present."""
    try:
        return run_healthcheck().is_ready
    except Exception:
        return False


# ── Per-component checkers ────────────────────────────────────────────────────

def _check_bedrock(aws_region: str, model_id: str) -> ComponentCheck:
    if not aws_region:
        return ComponentCheck("bedrock", "error", "AWS_REGION not set", required=True)
    if not model_id:
        return ComponentCheck("bedrock", "error", "BEDROCK_MODEL_ID not set", required=True)
    return ComponentCheck("bedrock", "ok", f"region={aws_region}", required=True)


def _check_gcp(projects: list, gcloud_path: str) -> ComponentCheck:
    if not projects:
        return ComponentCheck("gcp", "error", "GCP_PROJECTS not set", required=True)
    return ComponentCheck("gcp", "ok", f"{len(projects)} project(s)", required=True)


def _check_k8s(namespace: str, cluster_mapping: str) -> ComponentCheck:
    if not namespace:
        return ComponentCheck(
            "k8s", "warning",
            "DEFAULT_NAMESPACE not set — namespace must be selected per query",
            required=True,
        )
    return ComponentCheck("k8s", "ok", f"namespace={namespace}", required=True)


def _check_gitlab(token: str, repo_url: str, token_map: list = None) -> ComponentCheck:
    if not token and not token_map:
        return ComponentCheck("gitlab", "error", "GITLAB_TOKEN not set", required=True)
    if not repo_url:
        return ComponentCheck(
            "gitlab", "warning",
            "GITLAB_REPO_URL not set — repo discovery may be limited",
            required=True,
        )
    source = "token_map" if token_map else "token"
    return ComponentCheck("gitlab", "ok", f"{source} present", required=True)


def _check_confluence(email: str, token: str, base_url: str) -> ComponentCheck:
    if not email or not token or not base_url:
        missing = [k for k, v in [("EMAIL", email), ("TOKEN", token), ("BASE_URL", base_url)] if not v]
        return ComponentCheck(
            "confluence", "missing",
            f"CONFLUENCE_{'/'.join(missing)} not set — runbook search disabled",
            required=False,
        )
    return ComponentCheck("confluence", "ok", "configured", required=False)


def _check_prometheus(url: str) -> ComponentCheck:
    if not url or url == "http://prometheus:9090":
        return ComponentCheck(
            "prometheus", "warning",
            "PROMETHEUS_URL using default — may not reach cluster Prometheus",
            required=False,
        )
    return ComponentCheck("prometheus", "ok", f"url={url}", required=False)
