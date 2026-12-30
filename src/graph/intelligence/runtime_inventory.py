"""
Runtime Inventory
==================
Reads actual K8s objects from a namespace — deployments, pods, services,
containers, labels, annotations — and returns a structured inventory.

This replaces blind suffix expansion. Instead of guessing aliases like
  order-service-api
  order-service-worker
  order-service-consumer   ← may not exist

we read what actually exists in the namespace and derive components from that.

TTL cache: 5 minutes per namespace (avoids repeated K8s API calls within
a single investigation session while staying fresh enough for incident work).
"""

from __future__ import annotations

import time
from typing import Any

from src.common.logger import get_logger

logger = get_logger()

_CACHE_TTL_SECONDS = 300  # 5 minutes
_inventory_cache: dict[str, tuple[float, dict]] = {}  # namespace → (ts, inventory)


def get_namespace_inventory(namespace: str, force: bool = False) -> dict:
    """
    Return the full runtime inventory for a namespace.

    Output shape:
    {
        "namespace": "production",
        "deployments": [{"name": ..., "labels": {...}, "replicas": ..., "containers": [...]}],
        "pods":        [{"name": ..., "labels": {...}, "phase": ..., "containers": [...]}],
        "services":    [{"name": ..., "labels": {...}, "selector": {...}}],
        "containers":  ["order-service-api", ...],   # flat deduplicated list
        "labels":      {"order-service-api": {"app.kubernetes.io/name": ...}},
        "annotations": {"order-service-api": {...}},
        "fetched_at":  1234567890.0,
        "source":      "k8s" | "cache" | "empty",
    }

    Falls back to empty inventory (not an error) when K8s is unreachable.
    """
    cached_ts, cached_inv = _inventory_cache.get(namespace, (0.0, {}))
    if not force and cached_inv and (time.time() - cached_ts) < _CACHE_TTL_SECONDS:
        logger.info(f"[runtime_inventory] cache_hit namespace={namespace}")
        return {**cached_inv, "source": "cache"}

    logger.info(f"[runtime_inventory] fetching namespace={namespace}")
    inventory = _fetch_inventory(namespace)
    _inventory_cache[namespace] = (time.time(), inventory)
    return inventory


def invalidate_cache(namespace: str | None = None) -> None:
    """Invalidate cache for a namespace, or all namespaces if None."""
    if namespace:
        _inventory_cache.pop(namespace, None)
    else:
        _inventory_cache.clear()


# ── Internal fetch ────────────────────────────────────────────────────────────

def _fetch_inventory(namespace: str) -> dict:
    deployments: list[dict] = []
    pods: list[dict] = []
    services: list[dict] = []
    all_containers: set[str] = set()
    labels_map: dict[str, dict] = {}
    annotations_map: dict[str, dict] = {}

    try:
        from src.integrations.kubernetes.kubernetes import _get_apps, _get_core, _ns
        ns = _ns(namespace)

        # ── Deployments ───────────────────────────────────────────────────────
        try:
            dep_result = _get_apps().list_namespaced_deployment(namespace=ns)
            for dep in dep_result.items:
                meta = dep.metadata
                labels = dict(meta.labels or {})
                annotations = dict(meta.annotations or {})
                containers = [c.name for c in (dep.spec.template.spec.containers or [])]

                name = (
                    labels.get("app.kubernetes.io/name")
                    or labels.get("app")
                    or meta.name
                )
                row = {
                    "name":        name,
                    "deploy_name": meta.name,
                    "labels":      labels,
                    "replicas":    dep.spec.replicas or 0,
                    "ready":       dep.status.ready_replicas or 0,
                    "containers":  containers,
                }
                deployments.append(row)
                labels_map[name] = labels
                annotations_map[name] = annotations
                for c in containers:
                    all_containers.add(c)

            logger.info(f"[runtime_inventory] deployments={len(deployments)} namespace={namespace}")
        except Exception as e:
            logger.warning(f"[runtime_inventory] deployments failed: {e}")

        # ── Pods (first 200 — enough to discover component names) ─────────────
        try:
            pod_result = _get_core().list_namespaced_pod(namespace=ns, limit=200)
            for pod in pod_result.items:
                meta = pod.metadata
                labels = dict(meta.labels or {})
                containers = [c.name for c in (pod.spec.containers or [])]
                name = (
                    labels.get("app.kubernetes.io/name")
                    or labels.get("app")
                    or meta.name
                )
                pods.append({
                    "name":       name,
                    "pod_name":   meta.name,
                    "labels":     labels,
                    "phase":      (pod.status.phase or "Unknown"),
                    "containers": containers,
                })
                for c in containers:
                    all_containers.add(c)

            logger.info(f"[runtime_inventory] pods={len(pods)} namespace={namespace}")
        except Exception as e:
            logger.warning(f"[runtime_inventory] pods failed: {e}")

        # ── Services ──────────────────────────────────────────────────────────
        try:
            svc_result = _get_core().list_namespaced_service(namespace=ns)
            for svc in svc_result.items:
                meta = svc.metadata
                labels = dict(meta.labels or {})
                selector = dict(svc.spec.selector or {})
                services.append({
                    "name":     meta.name,
                    "labels":   labels,
                    "selector": selector,
                })

            logger.info(f"[runtime_inventory] services={len(services)} namespace={namespace}")
        except Exception as e:
            logger.warning(f"[runtime_inventory] services failed: {e}")

    except Exception as e:
        logger.warning(f"[runtime_inventory] k8s unavailable namespace={namespace}: {e}")
        return _empty_inventory(namespace)

    if not deployments and not pods:
        logger.warning(f"[runtime_inventory] empty namespace={namespace}")
        return _empty_inventory(namespace)

    return {
        "namespace":   namespace,
        "deployments": deployments,
        "pods":        pods,
        "services":    services,
        "containers":  sorted(all_containers),
        "labels":      labels_map,
        "annotations": annotations_map,
        "fetched_at":  time.time(),
        "source":      "k8s",
    }


def _empty_inventory(namespace: str) -> dict:
    return {
        "namespace":   namespace,
        "deployments": [],
        "pods":        [],
        "services":    [],
        "containers":  [],
        "labels":      {},
        "annotations": {},
        "fetched_at":  time.time(),
        "source":      "empty",
    }


# ── Convenience: extract all deployment names from inventory ──────────────────

def get_deployment_names(inventory: dict) -> list[str]:
    """Return deduplicated list of deployment names from inventory."""
    seen: set[str] = set()
    names: list[str] = []
    for dep in inventory.get("deployments", []):
        n = dep.get("name", "")
        if n and n not in seen:
            seen.add(n)
            names.append(n)
    return names
