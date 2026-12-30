"""
Environment Resolution Node
==============================
Resolves region/cluster/namespace before entity resolution.
Priority: explicit input → conversation context → user memory → ask user.
"""

import json
from pathlib import Path

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()

ENV_REGISTRY_PATH = Path("config/environment_registry.json")


@safe_node("environment_resolution", fallback={"resolved_environment_status": "missing", "environment_confirmation_required": True})
def environment_resolution_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {}) or {}
    explicit_ns = parsed.get("namespace", "")
    if explicit_ns == "unknown":
        explicit_ns = ""

    # Load environment registry
    env_registry = _load_env_registry()
    all_namespaces = _extract_all_namespaces(env_registry)
    all_regions = list(env_registry.get("regions", {}).keys())
    all_clusters = _extract_all_clusters(env_registry)

    # Resolution priority
    region, cluster, namespace, source = _resolve_environment(
        state, parsed, explicit_ns, env_registry
    )

    if namespace:
        logger.info(f"[ENV RESOLUTION] resolved: region={region} cluster={cluster} namespace={namespace} source={source}")
        return {
            "resolved_region": region,
            "resolved_cluster": cluster,
            "resolved_namespace": namespace,
            "resolved_environment_status": "resolved",
            "environment_resolution_source": source,
            "environment_confirmation_required": False,
            "environment_resolution_reason": source,
            "available_regions": all_regions,
            "available_clusters": all_clusters,
            "available_namespaces": all_namespaces,
        }

    # Could not resolve — need confirmation
    logger.info(f"[ENV RESOLUTION] unresolved — need user confirmation")
    return {
        "resolved_region": region or "",
        "resolved_cluster": cluster or "",
        "resolved_namespace": "",
        "resolved_environment_status": "missing",
        "environment_resolution_source": "",
        "environment_confirmation_required": True,
        "environment_resolution_reason": "no_namespace_resolved",
        "available_regions": all_regions,
        "available_clusters": all_clusters,
        "available_namespaces": all_namespaces,
    }


def _resolve_environment(state: dict, parsed: dict, explicit_ns: str, env_registry: dict) -> tuple[str, str, str, str]:
    """Returns (region, cluster, namespace, source)."""

    # 1. Explicit user input
    if explicit_ns:
        region, cluster = _find_region_cluster_for_namespace(explicit_ns, env_registry)
        return region, cluster, explicit_ns, "explicit_input"

    # 2. Active conversation context
    active_ns = state.get("active_namespace", "")
    if active_ns and active_ns != "unknown":
        region, cluster = _find_region_cluster_for_namespace(active_ns, env_registry)
        return region, cluster, active_ns, "conversation_context"

    # 3. User memory — last environment
    last_env = state.get("user_last_environment", {}) or {}
    if last_env.get("namespace"):
        return (
            last_env.get("region", ""),
            last_env.get("cluster", ""),
            last_env["namespace"],
            "user_memory_last",
        )

    # 4. User memory — default environment
    default_ns = state.get("user_default_namespace", "")
    if default_ns:
        default_region = state.get("user_default_region", "")
        default_cluster = state.get("user_default_cluster", "")
        return default_region, default_cluster, default_ns, "user_memory_default"

    # 5. Single namespace in registry — auto-select
    all_ns = _extract_all_namespaces(env_registry)
    unique_ns = list(set(all_ns))
    if len(unique_ns) == 1:
        region, cluster = _find_region_cluster_for_namespace(unique_ns[0], env_registry)
        return region, cluster, unique_ns[0], "single_namespace_auto"

    # 6. DEFAULT_NAMESPACE from .env — operator-configured primary environment
    import os
    default_ns = os.environ.get("DEFAULT_NAMESPACE", "")
    if default_ns and default_ns in unique_ns:
        region, cluster = _find_region_cluster_for_namespace(default_ns, env_registry)
        return region, cluster, default_ns, "default_namespace_env"

    # 7. Service exists in only one namespace — check K8s
    service = parsed.get("service_name", "") or state.get("canonical_service_name", "")
    if service and service not in ("", "unknown") and unique_ns:
        try:
            from src.integrations.kubernetes.kubernetes import _get_apps, _ns
            found_in = []
            for ns in unique_ns:
                try:
                    result = _get_apps().list_namespaced_deployment(
                        namespace=_ns(ns),
                        label_selector=f"app={service}",
                        limit=1,
                    )
                    if result.items:
                        found_in.append(ns)
                except Exception:
                    pass
            if len(found_in) == 1:
                region, cluster = _find_region_cluster_for_namespace(found_in[0], env_registry)
                logger.info(f"[ENV RESOLUTION] service={service} found only in namespace={found_in[0]}")
                return region, cluster, found_in[0], "service_namespace_lookup"
        except Exception:
            pass

    # 8. Unresolved — ask user
    return "", "", "", ""


def _find_region_cluster_for_namespace(namespace: str, env_registry: dict) -> tuple[str, str]:
    """Find region and cluster for a given namespace."""
    for region, region_data in env_registry.get("regions", {}).items():
        for cluster, cluster_data in region_data.get("clusters", {}).items():
            if namespace in cluster_data.get("namespaces", []):
                return region, cluster
    return "", ""


def _extract_all_namespaces(env_registry: dict) -> list[str]:
    namespaces = []
    for region_data in env_registry.get("regions", {}).values():
        for cluster_data in region_data.get("clusters", {}).values():
            namespaces.extend(cluster_data.get("namespaces", []))
    return namespaces


def _extract_all_clusters(env_registry: dict) -> list[str]:
    clusters = []
    for region_data in env_registry.get("regions", {}).values():
        clusters.extend(region_data.get("clusters", {}).keys())
    return clusters


def _load_env_registry() -> dict:
    """Load environment registry from file, falling back to live K8s discovery."""
    # 1. Static file — fastest, used in production after setup_fresh.py
    if ENV_REGISTRY_PATH.exists():
        try:
            return json.loads(ENV_REGISTRY_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass

    # 2. Live K8s discovery — queries the connected cluster for real namespaces
    try:
        from src.integrations.kubernetes.kubernetes import _get_core
        import os
        core = _get_core()
        ns_list = core.list_namespace()
        # Filter to non-system namespaces
        skip = {"kube-system", "kube-public", "kube-node-lease", "default"}
        namespaces = [
            ns.metadata.name for ns in ns_list.items
            if ns.metadata.name not in skip
        ]
        if namespaces:
            # Try to get cluster name from kubeconfig
            cluster_name = "default"
            try:
                from kubernetes import config as k8s_config
                _, active = k8s_config.list_kube_config_contexts()
                cluster_name = active.get("context", {}).get("cluster", "default") if active else "default"
            except Exception:
                pass
            aws_region = os.environ.get("AWS_REGION", "us-east-1")
            registry = {
                "cloud": "aws",
                "regions": {
                    aws_region: {
                        "clusters": {
                            cluster_name: {
                                "cloud_account": "",
                                "namespaces": namespaces
                            }
                        }
                    }
                }
            }
            logger.info(f"[ENV REGISTRY] discovered {len(namespaces)} namespaces from K8s: {namespaces}")
            # Cache to disk so next load is instant
            try:
                ENV_REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
                ENV_REGISTRY_PATH.write_text(json.dumps(registry, indent=2), encoding="utf-8")
            except Exception:
                pass
            return registry
    except Exception as e:
        logger.debug(f"[ENV REGISTRY] K8s discovery failed: {e}")

    # 3. Last resort — DEFAULT_NAMESPACE from .env
    import os
    default_ns = os.environ.get("DEFAULT_NAMESPACE", "")
    aws_region = os.environ.get("AWS_REGION", "us-east-1")
    if default_ns:
        logger.warning(f"[ENV REGISTRY] falling back to DEFAULT_NAMESPACE={default_ns}")
        return {
            "cloud": "aws",
            "regions": {
                aws_region: {
                    "clusters": {
                        "default": {
                            "cloud_account": "",
                            "namespaces": [default_ns]
                        }
                    }
                }
            }
        }
    return {}
