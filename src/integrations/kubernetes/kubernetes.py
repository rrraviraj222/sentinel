from datetime import datetime, timezone
from kubernetes import client, config
from kubernetes.client.rest import ApiException
from langchain_core.tools import tool
from src.security import InputValidator
from src.integrations.resilience import with_retry
from src.common.logger import get_logger

logger = get_logger()

_default_namespace = ""


def set_default_namespace(ns: str):
    global _default_namespace
    _default_namespace = ns


def get_default_namespace() -> str:
    return _default_namespace


_core_v1: client.CoreV1Api | None = None
_apps_v1: client.AppsV1Api | None = None
_autoscaling_v1: client.AutoscalingV1Api | None = None
_custom_api: client.CustomObjectsApi | None = None


def load_kube_config():
    global _core_v1, _apps_v1, _autoscaling_v1, _custom_api
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    _core_v1 = client.CoreV1Api()
    _apps_v1 = client.AppsV1Api()
    _autoscaling_v1 = client.AutoscalingV1Api()
    _custom_api = client.CustomObjectsApi()


def _get_core() -> client.CoreV1Api:
    if _core_v1 is None:
        load_kube_config()
    return _core_v1


def _get_apps() -> client.AppsV1Api:
    if _apps_v1 is None:
        load_kube_config()
    return _apps_v1


def _get_autoscaling() -> client.AutoscalingV1Api:
    if _autoscaling_v1 is None:
        load_kube_config()
    return _autoscaling_v1


def _get_custom() -> client.CustomObjectsApi:
    if _custom_api is None:
        load_kube_config()
    return _custom_api


def _ns(namespace: str) -> str:
    ns = namespace.strip() if namespace else _default_namespace
    if not ns:
        raise ValueError(
            "No namespace configured. Please select a namespace in the sidebar first."
        )
    if not InputValidator.validate_namespace(ns):
        raise ValueError(f"Invalid namespace format: {ns}")
    return ns


def _label(service_name: str) -> str:
    if not service_name:
        return ""
    if not InputValidator.validate_label_selector(service_name):
        raise ValueError(f"Invalid service name format: {service_name}")
    return f"app.kubernetes.io/name={service_name}"


def _labels(service_name: str) -> list[str]:
    if not service_name:
        return [""]
    if not InputValidator.validate_service_name(service_name):
        raise ValueError(f"Invalid service name format: {service_name}")
    return [
        f"app.kubernetes.io/name={service_name}",
        f"app={service_name}",
        f"service={service_name}",
        f"k8s-app={service_name}",
    ]


def _age(creation_ts) -> str:
    if not creation_ts:
        return "?"
    delta = datetime.now(timezone.utc) - creation_ts.replace(tzinfo=timezone.utc) if creation_ts.tzinfo is None else datetime.now(timezone.utc) - creation_ts
    days = delta.days
    hours = delta.seconds // 3600
    mins = (delta.seconds % 3600) // 60
    if days > 0:
        return f"{days}d{hours}h"
    if hours > 0:
        return f"{hours}h{mins}m"
    return f"{mins}m"


def _safe_call(func, *args, **kwargs) -> str | object:
    try:
        return func(*args, **kwargs)
    except ApiException as e:
        error_msg = f"K8s API {e.status} — {e.reason}"
        if e.body:
            error_msg += f": {e.body[:300]}"
        logger.error(f"[k8s] {error_msg}")
        return f"Error: {error_msg}"
    except ValueError as e:
        logger.error(f"[k8s] Validation error: {str(e)}")
        return f"Error: {str(e)}"
    except Exception as e:
        logger.error(f"[k8s] Unexpected error: {str(e)[:100]}")
        return f"Error: {str(e)}"


def _format_pod_row(pod) -> str:
    name = pod.metadata.name
    ns = pod.metadata.namespace
    phase = pod.status.phase or "Unknown"

    restarts = 0
    ready_count = 0
    total_count = 0
    container_statuses = pod.status.container_statuses or []
    for cs in container_statuses:
        total_count += 1
        restarts += cs.restart_count
        if cs.ready:
            ready_count += 1

    age = _age(pod.metadata.creation_timestamp)
    node = pod.spec.node_name or ""
    ip = pod.status.pod_ip or ""

    return f"{name:<55} {ready_count}/{total_count}   {phase:<12} {restarts:<10} {age:<8} {ip:<16} {node}"


def _format_pod_list(pods) -> str:
    if not pods:
        return "No pods found."
    header = f"{'NAME':<55} READY STATUS       RESTARTS   AGE      IP               NODE"
    rows = [header] + [_format_pod_row(p) for p in pods]
    return "\n".join(rows)


def _format_deploy_row(dep) -> str:
    name = dep.metadata.name
    desired = dep.spec.replicas or 0
    status = dep.status
    ready = status.ready_replicas or 0
    available = status.available_replicas or 0
    updated = status.updated_replicas or 0
    age = _age(dep.metadata.creation_timestamp)
    return f"{name:<45} {ready}/{desired}   {updated:<10} {available:<12} {age}"


def _format_deploy_list(deploys) -> str:
    if not deploys:
        return "No deployments found."
    header = f"{'NAME':<45} READY  UP-TO-DATE AVAILABLE    AGE"
    rows = [header] + [_format_deploy_row(d) for d in deploys]
    return "\n".join(rows)


def _format_event(ev) -> str:
    ts = ""
    if ev.last_timestamp:
        ts = ev.last_timestamp.strftime("%Y-%m-%d %H:%M:%S")
    elif ev.event_time:
        ts = ev.event_time.strftime("%Y-%m-%d %H:%M:%S")
    kind = ev.involved_object.kind or ""
    obj_name = ev.involved_object.name or ""
    return f"{ts}  {ev.type:<10} {kind:<15} {obj_name:<45} {ev.reason:<20} {ev.message or ''}"


def _format_svc_row(svc) -> str:
    name = svc.metadata.name
    svc_type = svc.spec.type or ""
    cluster_ip = svc.spec.cluster_ip or ""
    ports = ", ".join(
        f"{p.port}/{p.protocol}" + (f"→{p.target_port}" if p.target_port else "")
        for p in (svc.spec.ports or [])
    )
    age = _age(svc.metadata.creation_timestamp)
    return f"{name:<45} {svc_type:<15} {cluster_ip:<18} {ports:<30} {age}"


def _format_describe_pod(pod) -> str:
    m = pod.metadata
    s = pod.status
    spec = pod.spec
    lines = [
        f"Name:         {m.name}",
        f"Namespace:    {m.namespace}",
        f"Node:         {spec.node_name or 'N/A'}",
        f"Status:       {s.phase}",
        f"IP:           {s.pod_ip or 'N/A'}",
        f"Age:          {_age(m.creation_timestamp)}",
    ]

    if m.labels:
        lines.append("Labels:")
        for k, v in m.labels.items():
            lines.append(f"  {k}={v}")

    for c in spec.containers:
        lines.append(f"\nContainer: {c.name}")
        lines.append(f"  Image:    {c.image}")
        if c.resources:
            req = c.resources.requests or {}
            lim = c.resources.limits or {}
            lines.append(f"  Requests: cpu={req.get('cpu', '?')} memory={req.get('memory', '?')}")
            lines.append(f"  Limits:   cpu={lim.get('cpu', '?')} memory={lim.get('memory', '?')}")
        if c.env:
            lines.append(f"  Env vars: {len(c.env)}")

    for cs in (s.container_statuses or []):
        lines.append(f"\nContainer Status: {cs.name}")
        lines.append(f"  Ready:    {cs.ready}")
        lines.append(f"  Restarts: {cs.restart_count}")
        if cs.state:
            if cs.state.running:
                lines.append(f"  State:    Running (since {cs.state.running.started_at})")
            elif cs.state.waiting:
                lines.append(f"  State:    Waiting — {cs.state.waiting.reason}: {cs.state.waiting.message or ''}")
            elif cs.state.terminated:
                t = cs.state.terminated
                lines.append(f"  State:    Terminated — reason={t.reason} exit_code={t.exit_code}")
                if t.message:
                    lines.append(f"            message={t.message}")
        if cs.last_state and cs.last_state.terminated:
            t = cs.last_state.terminated
            lines.append(f"  Last State: Terminated — reason={t.reason} exit_code={t.exit_code} at {t.finished_at}")

    if s.conditions:
        lines.append("\nConditions:")
        for cond in s.conditions:
            lines.append(f"  {cond.type:<20} {cond.status:<6} {cond.reason or ''} {cond.message or ''}")

    try:
        events = _get_core().list_namespaced_event(
            namespace=m.namespace,
            field_selector=f"involvedObject.name={m.name}",
        )
        if events.items:
            lines.append("\nEvents:")
            lines.append(f"  {'TIME':<22} {'TYPE':<10} {'REASON':<20} MESSAGE")
            for ev in sorted(events.items, key=lambda e: e.last_timestamp or e.event_time or datetime.min.replace(tzinfo=timezone.utc)):
                ts = ""
                if ev.last_timestamp:
                    ts = ev.last_timestamp.strftime("%Y-%m-%d %H:%M:%S")
                lines.append(f"  {ts:<22} {ev.type:<10} {ev.reason:<20} {ev.message or ''}")
    except Exception:
        pass

    return "\n".join(lines)


def _format_describe_deployment(dep) -> str:
    m = dep.metadata
    spec = dep.spec
    status = dep.status
    lines = [
        f"Name:         {m.name}",
        f"Namespace:    {m.namespace}",
        f"Age:          {_age(m.creation_timestamp)}",
        f"Replicas:     {spec.replicas} desired | {status.ready_replicas or 0} ready | {status.available_replicas or 0} available | {status.updated_replicas or 0} updated",
    ]

    if spec.strategy:
        lines.append(f"Strategy:     {spec.strategy.type}")
        if spec.strategy.rolling_update:
            ru = spec.strategy.rolling_update
            lines.append(f"  MaxSurge:       {ru.max_surge}")
            lines.append(f"  MaxUnavailable: {ru.max_unavailable}")

    if m.labels:
        lines.append("Labels:")
        for k, v in m.labels.items():
            lines.append(f"  {k}={v}")

    for c in spec.template.spec.containers:
        lines.append(f"\nContainer: {c.name}")
        lines.append(f"  Image:    {c.image}")
        if c.resources:
            req = c.resources.requests or {}
            lim = c.resources.limits or {}
            lines.append(f"  Requests: cpu={req.get('cpu', '?')} memory={req.get('memory', '?')}")
            lines.append(f"  Limits:   cpu={lim.get('cpu', '?')} memory={lim.get('memory', '?')}")
        if c.env:
            lines.append("  Env:")
            for e in c.env[:20]:
                if e.value:
                    lines.append(f"    {e.name}={e.value[:80]}")
                elif e.value_from:
                    src = e.value_from
                    if src.config_map_key_ref:
                        lines.append(f"    {e.name}=<configmap:{src.config_map_key_ref.name}/{src.config_map_key_ref.key}>")
                    elif src.secret_key_ref:
                        lines.append(f"    {e.name}=<secret:{src.secret_key_ref.name}/{src.secret_key_ref.key}>")

    if status.conditions:
        lines.append("\nConditions:")
        for cond in status.conditions:
            lines.append(f"  {cond.type:<25} {cond.status:<6} {cond.reason or ''} {cond.message or ''}")

    return "\n".join(lines)


@tool
@with_retry(max_attempts=3, timeout=15.0)
def get_pods(
    service_name: str = "",
    namespace: str = "",
    show_all: bool = False,
) -> str:
    """Get a list of all Kubernetes pods running in a namespace or for a specific service. Shows pod names, whether they are ready, current status (Running/Pending/CrashLoopBackOff/etc), how many times each pod has restarted, how long the pod has been running, its internal IP address, and which node it is running on. Use this when you need to see which pods are healthy and which are failing or restarting."""
    if not service_name:
        result = _safe_call(
            _get_core().list_namespaced_pod,
            namespace=_ns(namespace),
        )
        if isinstance(result, str):
            logger.warning(f"[k8s] list_pods failed for namespace={_ns(namespace)}: {result}")
            return result
        if result.items:
            logger.info(f"[k8s] list_pods found {len(result.items)} pods in {_ns(namespace)}")
            return _format_pod_list(result.items)
        logger.warning(f"[k8s] list_pods returned 0 pods for namespace={_ns(namespace)}")
        return f"No pods found in namespace '{_ns(namespace)}'."

    errors = []
    for label in _labels(service_name):
        if show_all:
            result = _safe_call(
                _get_core().list_pod_for_all_namespaces,
                label_selector=label,
            )
        else:
            result = _safe_call(
                _get_core().list_namespaced_pod,
                namespace=_ns(namespace),
                label_selector=label,
            )

        if isinstance(result, str):
            errors.append(result)
            continue

        if result.items:
            return _format_pod_list(result.items)

    # Fallback: prefix match if label selectors found nothing
    try:
        all_result = _safe_call(
            _get_core().list_namespaced_pod,
            namespace=_ns(namespace),
        )
        if not isinstance(all_result, str) and all_result.items:
            prefix = service_name.lower()
            matched = [p for p in all_result.items if p.metadata.name.lower().startswith(prefix)]
            if matched:
                logger.info(f"[k8s] list_pods: label selectors failed, prefix match found {len(matched)} pods for '{service_name}'")
                return _format_pod_list(matched)
            # If prefix also fails, show all pods with a note
            logger.info(f"[k8s] list_pods: no pods match '{service_name}', showing all {len(all_result.items)} pods in namespace")
            return f"No pods matching '{service_name}' found. Showing all pods in namespace:\n\n" + _format_pod_list(all_result.items)
    except Exception:
        pass

    if errors:
        return errors[-1]

    return f"No pods found for service '{service_name}' using known label selectors."


@tool
@with_retry(max_attempts=3, timeout=15.0)
def describe_pod(
    pod_name: str,
    namespace: str = "",
) -> str:
    """Get detailed information about a specific pod. Returns the pod's labels, container images, resource requests and limits (CPU/memory), environment variables, current state (Running/Waiting/Terminated), restart count, the reason why it exited (if crashed), the previous exit reason and code (if it has restarted), and all recent Kubernetes events for this pod. Use this to understand why a pod is crashing, stuck in a loop, or not starting. This is more detailed than get_pods."""
    if not InputValidator.validate_pod_name(pod_name):
        return f"Error: Invalid pod name format: {pod_name}"
    result = _safe_call(_get_core().read_namespaced_pod, name=pod_name, namespace=_ns(namespace))
    if isinstance(result, str):
        return result
    return _format_describe_pod(result)


@tool
@with_retry(max_attempts=3, timeout=15.0)
def get_pod_logs(
    pod_name: str,
    namespace: str = "",
    container: str = "",
    tail_lines: int = 100,
    since: str = "",
) -> str:
    """Get the current live logs from a running pod's container. Shows the most recent output written by the application. Use this to see error messages, debug output, and application behavior from a running pod. Note: logs are lost if the pod restarts, so use get_previous_pod_logs to see logs from before a crash."""
    if not InputValidator.validate_pod_name(pod_name):
        return f"Error: Invalid pod name format: {pod_name}"
    if container and not InputValidator.validate_container_name(container):
        return f"Error: Invalid container name format: {container}"
    
    kwargs = {"name": pod_name, "namespace": _ns(namespace), "tail_lines": tail_lines}
    if container:
        kwargs["container"] = container
    if since:
        units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
        since = since.strip().lower()
        for suffix, multiplier in units.items():
            if since.endswith(suffix):
                try:
                    kwargs["since_seconds"] = int(since[:-1]) * multiplier
                except ValueError:
                    pass
                break

    result = _safe_call(_get_core().read_namespaced_pod_log, **kwargs)
    if isinstance(result, str) and result.startswith("Error:"):
        return result
    return result if result else "(no logs)"


@tool
@with_retry(max_attempts=3, timeout=15.0)
def get_previous_pod_logs(
    pod_name: str,
    namespace: str = "",
    container: str = "",
    tail_lines: int = 100,
) -> str:
    """Get logs from the PREVIOUS container that crashed or was terminated. After a pod restarts, Kubernetes saves the logs from the previous container instance. Use this to see what caused a crash — errors, stack traces, OOM (Out of Memory) messages, and segfaults appear here, not in current logs. This is essential for debugging pod crashes and restart loops."""
    if not InputValidator.validate_pod_name(pod_name):
        return f"Error: Invalid pod name format: {pod_name}"
    if container and not InputValidator.validate_container_name(container):
        return f"Error: Invalid container name format: {container}"
    
    kwargs = {"name": pod_name, "namespace": _ns(namespace), "tail_lines": tail_lines, "previous": True}
    if container:
        kwargs["container"] = container

    result = _safe_call(_get_core().read_namespaced_pod_log, **kwargs)
    if isinstance(result, str) and result.startswith("Error:"):
        return result
    return result if result else "(no previous logs)"


@tool
@with_retry(max_attempts=3, timeout=15.0)
def get_deployments(
    service_name: str = "",
    namespace: str = "",
) -> str:
    """Get a list of all Kubernetes Deployments for a service. Shows the deployment name, how many pod replicas are desired vs how many are ready, how many are up-to-date, how many are available, and how long the deployment has existed. Use this to see if a deployment is at full health (desired == ready == available) or if it is in a degraded state (rolling out, failing to scale, or stuck)."""
    errors = []

    for label in _labels(service_name):
        result = _safe_call(
            _get_apps().list_namespaced_deployment,
            namespace=_ns(namespace),
            label_selector=label,
        )

        if isinstance(result, str):
            errors.append(result)
            continue

        if result.items:
            return _format_deploy_list(result.items)

    if errors:
        return errors[-1]

    return f"No deployments found for service '{service_name}' using known label selectors."


@tool
@with_retry(max_attempts=3, timeout=15.0)
def describe_deployment(
    deployment_name: str,
    namespace: str = "",
) -> str:
    """Get detailed information about a specific Kubernetes Deployment. Returns the desired number of replicas, how many are ready and available, the update strategy (RollingUpdate or Recreate), min surge/unavailable settings, all labels, container images, resource requests and limits, environment variables, and the current state conditions (progressing, available, etc). Use this to understand a deployment's configuration, health status, and why it might not be scaling or updating."""
    if not InputValidator.validate_deployment_name(deployment_name):
        return f"Error: Invalid deployment name format: {deployment_name}"
    result = _safe_call(_get_apps().read_namespaced_deployment, name=deployment_name, namespace=_ns(namespace))
    if isinstance(result, str):
        return result
    return _format_describe_deployment(result)


@tool
@with_retry(max_attempts=2, timeout=20.0)
def get_hpa(
    service_name: str = "",
    namespace: str = "",
) -> str:
    """Get the Horizontal Pod Autoscaler (HPA) status for a service. Shows what metrics the HPA is watching (CPU, memory, custom metrics), the current value of those metrics, the target threshold, the minimum and maximum number of replicas allowed, and how many replicas are currently running. Use this to understand if autoscaling is working, if the service has hit its min/max replica limits, or if metrics are not being collected."""
    try:
        api = _get_custom()
        result = api.list_namespaced_custom_object(
            group="autoscaling", version="v2", namespace=_ns(namespace), plural="horizontalpodautoscalers",
        )
        items = result.get("items", [])
        if service_name:
            items = [h for h in items if h["metadata"]["name"] == service_name
                     or h.get("spec", {}).get("scaleTargetRef", {}).get("name") == service_name]

        if not items:
            return "No HPA found."

        lines = [f"{'NAME':<40} REFERENCE              TARGETS                    MINPODS  MAXPODS  REPLICAS  AGE"]
        for h in items:
            name = h["metadata"]["name"]
            ref = h.get("spec", {}).get("scaleTargetRef", {})
            ref_str = f"{ref.get('kind', '')}/{ref.get('name', '')}"
            min_r = h.get("spec", {}).get("minReplicas", "?")
            max_r = h.get("spec", {}).get("maxReplicas", "?")
            cur = h.get("status", {}).get("currentReplicas", "?")

            targets = []
            for metric in h.get("status", {}).get("currentMetrics", []):
                mtype = metric.get("type", "")
                if mtype == "Resource":
                    res = metric.get("resource", {})
                    rname = res.get("name", "")
                    current = res.get("current", {}).get("averageUtilization", "?")
                    targets.append(f"{rname}:{current}%")
            target_str = ", ".join(targets) if targets else "?"

            lines.append(f"{name:<40} {ref_str:<22} {target_str:<26} {str(min_r):<8} {str(max_r):<8} {str(cur):<9}")
        return "\n".join(lines)

    except ApiException:
        result = _safe_call(_get_autoscaling().list_namespaced_horizontal_pod_autoscaler, namespace=_ns(namespace))
        if isinstance(result, str):
            return result
        items = result.items
        if service_name:
            items = [h for h in items if h.metadata.name == service_name
                     or h.spec.scale_target_ref.name == service_name]
        if not items:
            return "No HPA found."

        lines = [f"{'NAME':<40} REFERENCE              TARGETS    MINPODS  MAXPODS  REPLICAS"]
        for h in items:
            ref = f"{h.spec.scale_target_ref.kind}/{h.spec.scale_target_ref.name}"
            cpu = h.status.current_cpu_utilization_percentage
            target = h.spec.target_cpu_utilization_percentage
            target_str = f"{cpu or '?'}%/{target or '?'}%"
            lines.append(
                f"{h.metadata.name:<40} {ref:<22} {target_str:<10} "
                f"{h.spec.min_replicas or '?':<8} {h.spec.max_replicas or '?':<8} "
                f"{h.status.current_replicas or '?'}"
            )
        return "\n".join(lines)


@tool
@with_retry(max_attempts=3, timeout=15.0)
def get_events(
    namespace: str = "",
    field_selector: str = "",
) -> str:
    """Get all Kubernetes events in a namespace sorted by time. Events are warnings and status changes that Kubernetes generates (pod scheduled, container started, liveness probe failed, image pull failed, pod evicted, etc). Use this to see why pods are failing to start, being evicted, or crashing. You can filter events by object type or name to focus on a specific pod or deployment."""
    kwargs = {"namespace": _ns(namespace)}
    if field_selector:
        if not InputValidator.validate_label_selector(field_selector):
            return f"Error: Invalid field selector format: {field_selector}"
        kwargs["field_selector"] = field_selector

    result = _safe_call(_get_core().list_namespaced_event, **kwargs)
    if isinstance(result, str):
        return result

    events = sorted(
        result.items,
        key=lambda e: e.last_timestamp or e.event_time or datetime.min.replace(tzinfo=timezone.utc),
    )

    if not events:
        return "No events found."

    lines = [f"{'TIME':<22} {'TYPE':<10} {'KIND':<15} {'NAME':<45} {'REASON':<20} MESSAGE"]
    for ev in events[-50:]:
        lines.append(_format_event(ev))
    return "\n".join(lines)


@tool
@with_retry(max_attempts=2, timeout=20.0)
def get_resource_usage(
    service_name: str = "",
    namespace: str = "",
) -> str:
    """Get the current CPU and memory usage of all pods for a service (like running kubectl top pods). Shows actual CPU usage in millicores and memory usage in megabytes for each pod. Use this to see if pods are approaching their resource limits, if they are using much less than allocated (wasted resources), or if they are consuming more than expected (performance issue or memory leak)."""
    try:
        api = _get_custom()
        result = api.list_namespaced_custom_object(
            group="metrics.k8s.io", version="v1beta1",
            namespace=_ns(namespace), plural="pods",
        )
    except ApiException as e:
        return f"Error: metrics-server may not be running — {e.status}: {e.reason}"

    items = result.get("items", [])

    if service_name:
        label = _label(service_name)
        pod_result = _safe_call(_get_core().list_namespaced_pod, namespace=_ns(namespace), label_selector=label)
        if isinstance(pod_result, str):
            return pod_result
        pod_names = {p.metadata.name for p in pod_result.items}
        items = [i for i in items if i["metadata"]["name"] in pod_names]

    if not items:
        return "No metrics found."

    lines = [f"{'NAME':<55} {'CPU':<15} {'MEMORY':<15}"]
    for item in items:
        name = item["metadata"]["name"]
        cpu_total = 0
        mem_total = 0
        for c in item.get("containers", []):
            usage = c.get("usage", {})
            cpu_str = usage.get("cpu", "0")
            mem_str = usage.get("memory", "0")
            if cpu_str.endswith("n"):
                cpu_total += int(cpu_str[:-1])
            elif cpu_str.endswith("m"):
                cpu_total += int(cpu_str[:-1]) * 1_000_000
            if mem_str.endswith("Ki"):
                mem_total += int(mem_str[:-2]) * 1024
            elif mem_str.endswith("Mi"):
                mem_total += int(mem_str[:-2]) * 1024 * 1024
            elif mem_str.endswith("Gi"):
                mem_total += int(mem_str[:-2]) * 1024 * 1024 * 1024

        cpu_display = f"{cpu_total / 1_000_000:.0f}m" if cpu_total else "0m"
        mem_display = f"{mem_total // (1024 * 1024)}Mi" if mem_total else "0Mi"
        lines.append(f"{name:<55} {cpu_display:<15} {mem_display:<15}")
    return "\n".join(lines)


@tool
@with_retry(max_attempts=3, timeout=15.0)
def get_services(
    service_name: str = "",
    namespace: str = "",
) -> str:
    """Get all Kubernetes Service objects for a service. Shows the service name, type (ClusterIP, NodePort, LoadBalancer), internal cluster IP address, port mappings (internal port and target container port), and service age. Use this to check service discovery configuration and verify that the service is exposing the correct ports for internal or external traffic."""
    label = _label(service_name)
    result = _safe_call(_get_core().list_namespaced_service, namespace=_ns(namespace), label_selector=label)
    if isinstance(result, str):
        return result

    items = result.items
    if not items:
        return "No services found."

    lines = [f"{'NAME':<45} {'TYPE':<15} {'CLUSTER-IP':<18} {'PORTS':<30} AGE"]
    for svc in items:
        lines.append(_format_svc_row(svc))
    return "\n".join(lines)


@tool
@with_retry(max_attempts=3, timeout=15.0)
def get_configmap(
    configmap_name: str,
    namespace: str = "",
) -> str:
    """Get the full contents of a Kubernetes ConfigMap by name. Returns all key-value pairs stored in the ConfigMap. ConfigMaps store configuration files and application settings that are injected into pod environments. Use this to see what configuration values a pod is using, check if environment-specific settings are correct, or debug configuration-related issues."""
    if not InputValidator.validate_pod_name(configmap_name):
        return f"Error: Invalid ConfigMap name format: {configmap_name}"
    result = _safe_call(_get_core().read_namespaced_config_map, name=configmap_name, namespace=_ns(namespace))
    if isinstance(result, str):
        return result

    lines = [f"ConfigMap: {result.metadata.name} (namespace: {result.metadata.namespace})\n"]
    data = result.data or {}
    for key, value in data.items():
        lines.append(f"--- {key} ---")
        lines.append(value[:2000] if len(value) > 2000 else value)
        lines.append("")
    return "\n".join(lines) if data else "ConfigMap is empty."


@tool
@with_retry(max_attempts=2, timeout=20.0)
def get_node_usage() -> str:
    """Get the current CPU and memory usage of all Kubernetes nodes in the cluster (like running kubectl top nodes). Shows actual CPU usage in millicores and memory usage in megabytes for each node. Use this to see if the cluster is running out of resources, if one node is overloaded while others are underutilized, or if pods are being evicted due to cluster-wide resource pressure."""
    try:
        api = _get_custom()
        result = api.list_cluster_custom_object(
            group="metrics.k8s.io", version="v1beta1", plural="nodes",
        )
    except ApiException as e:
        return f"Error: metrics-server may not be running — {e.status}: {e.reason}"

    items = result.get("items", [])
    if not items:
        return "No node metrics found."

    lines = [f"{'NAME':<45} {'CPU':<15} {'MEMORY':<15}"]
    for item in items:
        name = item["metadata"]["name"]
        usage = item.get("usage", {})
        cpu_str = usage.get("cpu", "0")
        mem_str = usage.get("memory", "0")

        if cpu_str.endswith("n"):
            cpu_display = f"{int(cpu_str[:-1]) / 1_000_000:.0f}m"
        elif cpu_str.endswith("m"):
            cpu_display = cpu_str
        else:
            cpu_display = cpu_str

        if mem_str.endswith("Ki"):
            mem_display = f"{int(mem_str[:-2]) // 1024}Mi"
        elif mem_str.endswith("Mi"):
            mem_display = mem_str
        else:
            mem_display = mem_str

        lines.append(f"{name:<45} {cpu_display:<15} {mem_display:<15}")
    return "\n".join(lines)
