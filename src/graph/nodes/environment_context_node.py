"""
Environment Context Node
==========================
Resolves cloud / region / cluster / namespace before entity resolution.

Resolution order:
1. Explicit user input (parsed_input or raw_input keywords)
2. User memory (last confirmed environment)
3. Authenticated session (kubeconfig / GCP ADC)
4. Service history (where was this service last seen?)
5. Intelligent inference (single namespace, keyword hints)
6. Ask user only if still ambiguous
"""

import json
from pathlib import Path

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()

_ENV_REGISTRY_PATH = Path("config/environment_registry.json")


@safe_node("environment_context", fallback={"environment_context": {}, "resolved_environment_status": "missing"})
def environment_context_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {}) or {}
    raw = (state.get("raw_input", "") or "").lower()
    user_id = state.get("user_id", "default")
    service = parsed.get("service_name", "") or state.get("active_service", "")

    registry = _load_registry()
    all_envs = _flatten_registry(registry)

    # ── Resolution cascade ────────────────────────────────────────────────────

    ctx, source = _resolve_explicit(parsed, raw, all_envs)

    if not ctx:
        ctx, source = _resolve_active_context(state, all_envs)

    if not ctx:
        ctx, source = _resolve_user_memory(user_id)

    if not ctx:
        ctx, source = _resolve_legacy_memory(state, user_id)

    if not ctx:
        ctx, source = _resolve_default_namespace(all_envs)

    if not ctx:
        ctx, source = _resolve_session(registry)

    if not ctx and service:
        ctx, source = _resolve_service_history(service)

    if not ctx:
        ctx, source = _resolve_inference(raw, all_envs, registry)

    # ── Finalize ──────────────────────────────────────────────────────────────

    if ctx:
        ctx = _enrich(ctx, registry)
        ctx["source"] = source
        logger.info(
            f"[ENV CONTEXT FINALIZED] cloud={ctx.get('cloud')} region={ctx.get('region')} "
            f"cluster={ctx.get('cluster')} namespace={ctx.get('namespace')} source={source}"
        )
        _persist(user_id, service, ctx, email=state.get("user_email", ""))
        return _state_output(ctx, all_envs, "resolved")

    # ── Unresolved — ask user ─────────────────────────────────────────────────
    logger.info("[ENV USER CONFIRMATION] environment could not be resolved — asking user")
    return _state_output({}, all_envs, "missing")


# ── Resolution strategies ─────────────────────────────────────────────────────

def _resolve_explicit(parsed: dict, raw: str, all_envs: list[dict]) -> tuple[dict, str]:
    """Match explicit namespace/region/cluster from parsed input or raw text."""

    # Explicit namespace in parsed_input
    ns = parsed.get("namespace", "")
    if ns and ns not in ("unknown", ""):
        match = _find_env(namespace=ns, envs=all_envs)
        if match:
            logger.info(f"[ENV CONTEXT RESOLUTION] explicit namespace match: {ns}")
            return match, "explicit_input"
        # Namespace mentioned but not in registry — still use it
        return {"namespace": ns, "cloud": "", "region": "", "cluster": "", "confidence": 0.70}, "explicit_input"

    # Keyword scan of raw input — check namespace/cluster/region values
    for env in all_envs:
        for field in ("namespace", "cluster", "region"):
            val = env.get(field, "")
            if val and val.lower() in raw:
                logger.info(f"[ENV CONTEXT RESOLUTION] raw keyword match: {field}={val}")
                return env, "explicit_input"

    return {}, ""


def _resolve_active_context(state: dict, all_envs: list[dict]) -> tuple[dict, str]:
    """Use active_namespace from ongoing conversation context."""
    ns = state.get("active_namespace", "") or ""
    if ns and ns != "unknown":
        match = _find_env(namespace=ns, envs=all_envs)
        if match:
            logger.info(f"[ENV CONTEXT RESOLUTION] active conversation context: namespace={ns}")
            return match, "conversation_context"
    return {}, ""


def _resolve_user_memory(user_id: str) -> tuple[dict, str]:
    """Load last confirmed environment from user memory."""
    try:
        from src.memory.user_context_memory import get_user_environment
        env = get_user_environment(user_id)
        if env.get("namespace"):
            logger.info(f"[ENV MEMORY HIT] user={user_id} namespace={env['namespace']}")
            return {
                "cloud": env.get("cloud", ""),
                "region": env.get("region", ""),
                "cluster": env.get("cluster", ""),
                "namespace": env["namespace"],
                "confidence": 0.85,
            }, "user_memory"
    except Exception:
        pass
    return {}, ""


def _resolve_legacy_memory(state: dict, user_id: str) -> tuple[dict, str]:
    """Read legacy user memory fields set by user_memory_load_node."""
    # Try user_last_environment first (most specific)
    last = state.get("user_last_environment", {}) or {}
    ns = last.get("namespace", "")
    region = last.get("region", "")
    cluster = last.get("cluster", "")

    # Fall back to default fields
    if not ns:
        ns = state.get("user_default_namespace", "") or ""
        region = state.get("user_default_region", "") or ""
        cluster = state.get("user_default_cluster", "") or ""

    if not ns:
        return {}, ""

    logger.info(f"[ENV LEGACY MEMORY HIT] user={user_id} namespace={ns} region={region} cluster={cluster}")
    ctx = {
        "cloud": "",
        "region": region,
        "cluster": cluster,
        "namespace": ns,
        "confidence": 0.80,
    }

    # Migrate into unified store so future runs use the fast path
    try:
        from src.memory.user_context_memory import save_user_environment
        save_user_environment(user_id, ctx, email=email)
        logger.info(f"[ENV MEMORY MIGRATED] user={user_id} namespace={ns} -> unified store")
    except Exception:
        pass

    return ctx, "legacy_user_memory"


def _resolve_session(registry: dict) -> tuple[dict, str]:
    """Try to infer environment from active kubeconfig context or GCP ADC."""
    # kubeconfig current context
    try:
        from kubernetes import config as k8s_config
        contexts, active = k8s_config.list_kube_config_contexts()
        if active:
            namespace = active.get("context", {}).get("namespace", "")
            all_envs = _flatten_registry(registry)
            if namespace:
                match = _find_env(namespace=namespace, envs=all_envs)
                if match:
                    logger.info(f"[ENV CONTEXT RESOLUTION] kubeconfig namespace: {namespace}")
                    return match, "kubeconfig_session"
    except Exception:
        pass

    # GCP ADC project
    try:
        import subprocess
        result = subprocess.run(
            ["gcloud", "config", "get-value", "project"],
            capture_output=True, text=True, timeout=3
        )
        project = result.stdout.strip()
        if project:
            all_envs = _flatten_registry(registry)
            match = _find_env(cloud_account=project, envs=all_envs)
            if match:
                logger.info(f"[ENV CONTEXT RESOLUTION] GCP ADC project: {project}")
                return match, "gcp_session"
    except Exception:
        pass

    return {}, ""


def _resolve_default_namespace(all_envs: list[dict]) -> tuple[dict, str]:
    """Use DEFAULT_NAMESPACE from .env — operator-configured primary namespace."""
    import os
    default_ns = os.environ.get("DEFAULT_NAMESPACE", "")
    if not default_ns:
        return {}, ""
    unique_ns = list({e["namespace"] for e in all_envs if e.get("namespace")})
    if default_ns in unique_ns:
        match = _find_env(namespace=default_ns, envs=all_envs)
        if match:
            logger.info(f"[ENV CONTEXT RESOLUTION] DEFAULT_NAMESPACE from .env: {default_ns}")
            return match, "default_namespace_env"
    return {}, ""


def _resolve_service_history(service: str) -> tuple[dict, str]:
    """Check where this service was last seen."""
    try:
        from src.memory.user_context_memory import get_service_environment
        env = get_service_environment(service)
        if env.get("namespace"):
            logger.info(f"[ENV CONTEXT RESOLUTION] service history: {service} -> {env['namespace']}")
            return {
                "cloud": env.get("cloud", ""),
                "region": env.get("region", ""),
                "cluster": env.get("cluster", ""),
                "namespace": env["namespace"],
                "confidence": 0.80,
            }, "service_history"
    except Exception:
        pass
    return {}, ""


def _resolve_inference(raw: str, all_envs: list[dict], registry: dict) -> tuple[dict, str]:
    """Infer environment from keyword hints or single-option auto-select."""
    import os

    # Single namespace in registry — auto-select
    unique_ns = list({e["namespace"] for e in all_envs if e.get("namespace")})
    if len(unique_ns) == 1:
        match = _find_env(namespace=unique_ns[0], envs=all_envs)
        logger.info(f"[ENV INFERENCE] single namespace auto-select: {unique_ns[0]}")
        return match or {"namespace": unique_ns[0], "cloud": "", "region": "", "cluster": "", "confidence": 0.75}, "single_namespace_auto"

    # DEFAULT_NAMESPACE from .env — operator-configured primary namespace.
    # Only used when no explicit input, no user memory, no session match.
    # The user can always override by mentioning a namespace in their query.
    default_ns = os.environ.get("DEFAULT_NAMESPACE", "")
    if default_ns and default_ns in unique_ns:
        match = _find_env(namespace=default_ns, envs=all_envs)
        if match:
            logger.info(f"[ENV INFERENCE] DEFAULT_NAMESPACE from .env: {default_ns}")
            return match, "default_namespace_env"

    # Keyword hints: prod, staging, dev, rc
    env_hints = {
        "prod": ["prod", "production"],
        "staging": ["staging", "stage"],
        "dev": ["dev", "development"],
        "rc": ["rc", "release-candidate"],
    }
    for env in all_envs:
        ns = env.get("namespace", "").lower()
        for hint_key, keywords in env_hints.items():
            if any(kw in raw for kw in keywords) and hint_key in ns:
                logger.info(f"[ENV INFERENCE] keyword hint '{hint_key}' -> namespace={env['namespace']}")
                return env, "keyword_inference"

    return {}, ""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _load_registry() -> dict:
    """Load environment registry — delegates to the smart loader that does
    runtime K8s discovery and DEFAULT_NAMESPACE fallback if file is missing."""
    from src.graph.nodes.environment_resolution_node import _load_env_registry
    return _load_env_registry()


def _flatten_registry(registry: dict) -> list[dict]:
    """Flatten registry into a list of {cloud, region, cluster, namespace, cloud_account} dicts."""
    envs = []
    cloud = registry.get("cloud", "")
    for region, region_data in registry.get("regions", {}).items():
        for cluster, cluster_data in region_data.get("clusters", {}).items():
            cloud_account = cluster_data.get("cloud_account", "")
            for ns in cluster_data.get("namespaces", []):
                envs.append({
                    "cloud": cloud,
                    "region": region,
                    "cluster": cluster,
                    "namespace": ns,
                    "cloud_account": cloud_account,
                    "confidence": 1.0,
                })
    return envs


def _find_env(envs: list[dict], namespace: str = "", cluster: str = "", region: str = "", cloud_account: str = "") -> dict:
    """Find first matching env entry by any field."""
    for e in envs:
        if namespace and e.get("namespace", "").lower() == namespace.lower():
            return e
        if cluster and e.get("cluster", "").lower() == cluster.lower():
            return e
        if region and e.get("region", "").lower() == region.lower():
            return e
        if cloud_account and e.get("cloud_account", "").lower() == cloud_account.lower():
            return e
    return {}


def _enrich(ctx: dict, registry: dict) -> dict:
    """Fill missing fields from registry if possible."""
    if not ctx.get("cloud"):
        ctx["cloud"] = registry.get("cloud", "")
    ctx.setdefault("confidence", 0.90)
    return ctx


def _persist(user_id: str, service: str, ctx: dict, email: str = "") -> None:
    """Save resolved environment to memory for future use."""
    try:
        from src.memory.user_context_memory import save_user_environment, save_service_environment
        save_user_environment(user_id, ctx, email=email)
        if service:
            save_service_environment(service, ctx)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"[ENV CONTEXT] _persist failed: {e}")
        pass


def _state_output(ctx: dict, all_envs: list[dict], status: str) -> dict:
    """Build the state dict returned by this node."""
    unique_ns = sorted({e["namespace"] for e in all_envs if e.get("namespace")})
    unique_clusters = sorted({e["cluster"] for e in all_envs if e.get("cluster")})
    unique_regions = sorted({e["region"] for e in all_envs if e.get("region")})

    return {
        "environment_context": ctx,
        # Flat fields consumed by downstream nodes (backward compat)
        "resolved_region": ctx.get("region", ""),
        "resolved_cluster": ctx.get("cluster", ""),
        "resolved_namespace": ctx.get("namespace", ""),
        "resolved_environment_status": status,
        "environment_resolution_source": ctx.get("source", ""),
        "environment_confirmation_required": status != "resolved",
        "available_namespaces": unique_ns,
        "available_clusters": unique_clusters,
        "available_regions": unique_regions,
    }
