"""
Service Context
================
Per-service namespace and repo context.
Different services in a dependency chain can live in different namespaces.

State field: service_contexts (dict)
Shape:
{
    "order-service": {
        "namespace": "production",
        "repo_slug": "order-service",
        "repo_url": "https://...",
        "source": "registry",
        "confidence": 0.95,
    },
    "gcp-trace-mcp": {
        "namespace": "production",
        "repo_slug": "gcp-trace-mcp",
        "repo_url": "https://...",
        "source": "repo_url",
        "confidence": 0.80,
    },
}
"""

from src.common.logger import get_logger

logger = get_logger()

_DEFAULT_NAMESPACE = ""  # Never hardcode — resolved from user memory or env


def get_service_context(state: dict, service_name: str) -> dict:
    """Return the context dict for a service, or empty dict if not found."""
    contexts = state.get("service_contexts") or {}
    return contexts.get(service_name) or {}


def upsert_service_context(
    state: dict,
    service_name: str,
    namespace: str | None = None,
    repo_slug: str | None = None,
    repo_url: str | None = None,
    source: str | None = None,
    confidence: float | None = None,
) -> None:
    """
    Write or update service context in state.
    Only overwrites a field if the new value is non-empty and
    the new confidence >= existing confidence (higher confidence wins).
    """
    if not service_name:
        return

    if "service_contexts" not in state or state["service_contexts"] is None:
        state["service_contexts"] = {}

    existing = state["service_contexts"].get(service_name, {})
    existing_conf = existing.get("confidence", 0.0)
    new_conf = confidence if confidence is not None else existing_conf

    # Only overwrite if new confidence is >= existing
    if new_conf < existing_conf:
        return

    updated = dict(existing)
    if namespace:
        updated["namespace"] = namespace
    if repo_slug:
        updated["repo_slug"] = repo_slug
    if repo_url:
        updated["repo_url"] = repo_url
    if source:
        updated["source"] = source
    if confidence is not None:
        updated["confidence"] = confidence

    state["service_contexts"][service_name] = updated

    logger.info(
        f"[service_context] upsert service={service_name} "
        f"namespace={updated.get('namespace', '')} "
        f"repo={updated.get('repo_slug', '')} "
        f"source={updated.get('source', '')} "
        f"confidence={updated.get('confidence', 0):.2f}"
    )


def get_namespace_for_service(
    state: dict,
    service_name: str,
    fallback: str = _DEFAULT_NAMESPACE,
) -> str:
    """
    Resolve namespace for a specific service.
    Priority:
    1. service_contexts[service_name].namespace
    2. state.resolved_namespace  (global resolved)
    3. state.active_namespace
    4. state.user_default_namespace
    5. fallback
    """
    ctx = get_service_context(state, service_name)
    ns = (
        ctx.get("namespace")
        or state.get("resolved_namespace")
        or state.get("active_namespace")
        or state.get("user_default_namespace")
        or fallback
    )
    if ns == "unknown":
        ns = fallback

    logger.info(f"[service_context] lookup service={service_name} namespace={ns}")
    return ns


def get_repo_for_service(state: dict, service_name: str) -> dict:
    """Return repo_url and repo_slug for a service from service_contexts."""
    ctx = get_service_context(state, service_name)
    return {
        "repo_url": ctx.get("repo_url", ""),
        "repo_slug": ctx.get("repo_slug", ""),
    }
