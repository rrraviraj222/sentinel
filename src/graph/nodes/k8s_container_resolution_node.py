"""
K8s Container Resolution Node
================================
Resolves app containers for log fetching using hybrid classification.
Never asks the user during normal RCA flow.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("k8s_container_resolution", fallback={"container_resolution_status": "missing"})
def k8s_container_resolution_node(state: IncidentState) -> dict:
    # Skip if already resolved (e.g. re-invocation after confirmation)
    if state.get("container_resolution_status") in ("resolved", "user_confirmed"):
        return {}

    # Skip for guidance/how-to queries
    if not state.get("requires_live_service", True):
        return {"container_resolution_status": "missing"}

    service = state.get("resolved_k8s_name") or (state.get("parsed_input") or {}).get("service_name", "")
    namespace = state.get("resolved_namespace", "") or ""

    if not service:
        return {"container_resolution_status": "missing"}

    # 1. Registry preferred_container (fastest path)
    preferred = _get_registry_container(service, namespace)
    if preferred:
        logger.info(f"[K8S CONTAINER AUTO RESOLUTION] registry preferred: service={service} container={preferred}")
        return _resolved(preferred, [preferred])

    # 2. User memory (previously seen)
    remembered = _get_remembered_container(state, service)
    if remembered:
        logger.info(f"[K8S CONTAINER AUTO RESOLUTION] memory hit: service={service} container={remembered}")
        return _resolved(remembered, [remembered])

    # 3. Fetch pod spec
    raw_containers = _fetch_pod_container_specs(service, namespace)
    if not raw_containers:
        logger.info(f"[K8S CONTAINER AUTO RESOLUTION] no containers fetched for {service}, proceeding without")
        return {"container_resolution_status": "missing"}

    if len(raw_containers) == 1:
        name = raw_containers[0]["name"]
        logger.info(f"[K8S CONTAINER AUTO RESOLUTION] single container: {name}")
        return _resolved(name, [name])

    # 4. Classify all containers
    from src.graph.intelligence.container_classifier import classify_containers
    classifications = classify_containers(raw_containers)

    app_containers = [c["container_name"] for c in classifications if c["container_role"] == "app"]
    unknown_containers = [c["container_name"] for c in classifications if c["container_role"] == "unknown"]
    filtered = [c["container_name"] for c in classifications if c["container_role"] in ("proxy", "sidecar", "telemetry")]

    if filtered:
        logger.info(f"[K8S CONTAINER FILTERED SIDECAR] service={service} filtered={filtered}")

    # App containers + unknowns (unknowns included defensively)
    candidates = app_containers + unknown_containers

    if not candidates:
        # All classified as proxy/sidecar/telemetry — fall back to all
        candidates = [c["name"] for c in raw_containers]

    if len(candidates) == 1:
        logger.info(f"[K8S CONTAINER AUTO RESOLUTION] resolved: {candidates[0]}")
        return _resolved(candidates[0], candidates)

    # Multiple app containers — fetch all, merge in k8s_node
    logger.info(f"[K8S MULTI-CONTAINER MERGE] service={service} containers={candidates}")
    return {
        "resolved_k8s_container": "",
        "available_k8s_containers": candidates,
        "container_resolution_status": "resolved",
    }


def _resolved(container: str, available: list[str]) -> dict:
    return {
        "resolved_k8s_container": container,
        "available_k8s_containers": available,
        "container_resolution_status": "resolved",
    }


def _get_registry_container(service: str, namespace: str) -> str:
    try:
        from src.pipeline.service_registry import _all_rows
        return (_all_rows(namespace).get(service) or {}).get("preferred_container", "")
    except Exception:
        return ""


def _get_remembered_container(state: dict, service: str) -> str:
    try:
        aliases = state.get("user_service_aliases", {}) or {}
        return (aliases.get(service.lower().strip()) or {}).get("preferred_container", "")
    except Exception:
        return ""


def _fetch_pod_container_specs(service: str, namespace: str) -> list[dict]:
    """Fetch full container specs (name, image, ports, probes, resources) from pod spec."""
    try:
        from src.integrations.kubernetes.kubernetes import _get_core, _labels, _ns
        core = _get_core()
        for label in _labels(service):
            result = core.list_namespaced_pod(namespace=_ns(namespace), label_selector=label)
            if result.items:
                pod = result.items[0]
                return [_extract_container_spec(c) for c in (pod.spec.containers or [])]
    except Exception as e:
        logger.debug(f"[K8S CONTAINER AUTO RESOLUTION] pod fetch failed: {e}")
    return []


def _extract_container_spec(c) -> dict:
    """Extract classification-relevant fields from a K8s container spec object."""
    ports = []
    for p in (c.ports or []):
        if p.container_port:
            ports.append(p.container_port)

    liveness_path = ""
    readiness_path = ""
    if c.liveness_probe and c.liveness_probe.http_get:
        liveness_path = c.liveness_probe.http_get.path or ""
    if c.readiness_probe and c.readiness_probe.http_get:
        readiness_path = c.readiness_probe.http_get.path or ""

    resources = {}
    if c.resources:
        resources = {
            "limits": {k: v for k, v in (c.resources.limits or {}).items()},
            "requests": {k: v for k, v in (c.resources.requests or {}).items()},
        }

    return {
        "name": c.name,
        "image": c.image or "",
        "ports": ports,
        "liveness_probe_path": liveness_path,
        "readiness_probe_path": readiness_path,
        "resources": resources,
    }
