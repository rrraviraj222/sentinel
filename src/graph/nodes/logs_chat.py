from src.state.incident_state import IncidentState
from src.common.logger import get_logger

logger = get_logger()


def logs_chat_node(state: IncidentState) -> dict:

    raw_k8s = state.get("raw_k8s_evidence", {}) or {}
    raw_gcp = state.get("raw_gcp_evidence", {}) or {}

    output = []
    output.append("# LOG ANALYSIS")
    output.append("")

    # ── K8S LOGS ──

    k8s_logs = raw_k8s.get("logs")
    previous_logs = raw_k8s.get("previous_logs")
    events = raw_k8s.get("events")

    # If no cached logs, fetch live from pods
    if not k8s_logs and not previous_logs and not events:
        k8s_logs = _fetch_live_logs(state)

    if k8s_logs:
        output.append("## Kubernetes Pod Logs")
        output.append("```")
        output.append(str(k8s_logs)[:80000])
        output.append("```")
        output.append("")

    if previous_logs:
        output.append("## Previous Pod Logs")
        output.append("```")
        output.append(str(previous_logs)[:4000])
        output.append("```")
        output.append("")

    if events:
        output.append("## Kubernetes Events")
        output.append("```")
        output.append(str(events)[:4000])
        output.append("```")
        output.append("")

    # ── GCP LOGS ──

    error_logs = raw_gcp.get("error_logs")
    trace_logs = raw_gcp.get("trace_logs")

    if error_logs:
        output.append("## GCP Error Logs")
        output.append("```")
        output.append(str(error_logs)[:8000])
        output.append("```")
        output.append("")

    if trace_logs:
        output.append("## Trace Logs")
        output.append("```")
        output.append(str(trace_logs)[:4000])
        output.append("```")
        output.append("")

    # ── FALLBACK ──

    if (
        not k8s_logs
        and not previous_logs
        and not events
        and not error_logs
        and not trace_logs
    ):
        output.append("No logs available in current investigation context.")

    # Resolve service/namespace for context carry-forward
    service = (
        state.get("canonical_service_name")
        or state.get("active_service")
        or (state.get("parsed_input") or {}).get("service_name", "")
    )
    namespace = (
        state.get("resolved_namespace")
        or state.get("active_namespace")
        or "production"
    )

    return {
        "final_answer": "\n".join(output),
        "direct_answer": "",
        "final_markdown": "",
        "active_service": service,
        "active_namespace": namespace,
    }


def _fetch_live_logs(state: IncidentState) -> str:
    """Fetch live pod logs for the resolved service — all pods per component.
    If user query mentions a specific pod name, only fetch from that pod."""
    service = (
        state.get("canonical_service_name")
        or state.get("active_service")
        or (state.get("parsed_input") or {}).get("service_name", "")
    )
    namespace = (
        state.get("resolved_namespace")
        or state.get("active_namespace")
        or "production"
    )

    if not service or service == "unknown":
        return ""

    try:
        from src.integrations.kubernetes.kubernetes import (
            _get_core, _labels, _ns, get_pod_logs,
        )

        # Resolve components to get all deployments for this service
        components = _resolve_components(service, namespace)

        # Fetch all pods matching the service label (single API call)
        core = _get_core()
        ns = _ns(namespace)
        all_pods = []
        for label in _labels(service):
            result = core.list_namespaced_pod(namespace=ns, label_selector=label)
            if result.items:
                all_pods = result.items
                break

        if not all_pods:
            return f"No pods found for {service} in {namespace}"

        # Check if user asked for a specific pod by name
        specific_pod = _extract_specific_pod(state, all_pods)

        if specific_pod:
            # Single-pod mode: more lines since only one pod
            pod = specific_pod
            pod_name = pod.metadata.name
            containers = [
                c.name for c in (pod.spec.containers or [])
                if c.name not in ("linkerd-proxy", "otlp", "istio-proxy")
            ]
            container = containers[0] if containers else ""
            logs = get_pod_logs.invoke({
                "pod_name": pod_name,
                "namespace": namespace,
                "container": container,
                "tail_lines": 80,
                "since": "30m",
            })
            logger.info(f"[logs_chat] fetched live logs from 1 pod ({pod_name}) for {service}")
            if logs and logs != "(no logs)":
                return f"--- {pod_name} ({container}) ---\n{logs}\n"
            return f"No recent logs from {pod_name}"

        # Multi-pod mode: all running pods across all components
        target_pods = []
        for comp_name in components:
            prefix = comp_name + "-"
            if any(
                other != comp_name and other.startswith(comp_name + "-")
                for other in components
            ):
                continue
            for p in all_pods:
                if p.metadata.name.startswith(prefix) and p.status.phase == "Running":
                    target_pods.append((comp_name, p))

        # Budget: ~70 total lines spread across pods, min 8 per pod
        tail_per_pod = max(8, 70 // max(len(target_pods), 1))

        all_logs = []
        fetched_pods: set = set()
        for comp_name, pod in target_pods:
            if pod.metadata.name in fetched_pods:
                continue
            pod_name = pod.metadata.name
            containers = [
                c.name for c in (pod.spec.containers or [])
                if c.name not in ("linkerd-proxy", "otlp", "istio-proxy")
            ]
            container = containers[0] if containers else ""
            logs = get_pod_logs.invoke({
                "pod_name": pod_name,
                "namespace": namespace,
                "container": container,
                "tail_lines": tail_per_pod,
                "since": "30m",
            })
            if logs and logs != "(no logs)":
                all_logs.append(f"--- {pod_name} ({container}) ---")
                all_logs.append(logs)
                all_logs.append("")
            fetched_pods.add(pod_name)

        logger.info(f"[logs_chat] fetched live logs from {len(all_logs)//3} pods for {service}")
        return "\n".join(all_logs) if all_logs else ""

    except Exception as e:
        logger.warning(f"[logs_chat] live log fetch failed: {e}")
        return f"Error fetching logs: {e}"


def _extract_specific_pod(state: IncidentState, all_pods: list) -> object | None:
    """If user query mentions a specific pod name, return that pod object."""
    query = (state.get("raw_input") or state.get("direct_question") or "").lower()
    if not query:
        return None
    for pod in all_pods:
        if pod.metadata.name.lower() in query:
            return pod
    return None


def _resolve_components(service: str, namespace: str) -> list[str]:
    """Get component deployment names for a service."""
    try:
        from src.graph.intelligence.service_component_resolver import resolve_service_components
        result = resolve_service_components(service, namespace)
        names = result.get("query_names", [])
        return names if names else [service]
    except Exception:
        return [service]
