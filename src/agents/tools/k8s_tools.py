"""
K8s Sub-Agent Tools
====================
Tools available to the K8s ReAct sub-agent.
Each wraps an existing K8s integration function.
"""
from __future__ import annotations

from src.agents.subagent import Tool
from src.common.logger import get_logger

logger = get_logger()


# ── Tool implementations ──────────────────────────────────────────────────────

def _list_pods(service_name: str = "", namespace: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_pods
    return get_pods.func(service_name=service_name, namespace=namespace)


def _get_pod_detail(pod_name: str, namespace: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import describe_pod
    return describe_pod.func(pod_name=pod_name, namespace=namespace)


def _get_logs(pod_name: str, namespace: str = "", container: str = "", tail_lines: int = 100, **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_pod_logs
    return get_pod_logs.func(pod_name=pod_name, namespace=namespace, container=container, tail_lines=tail_lines)


def _get_previous_logs(pod_name: str, namespace: str = "", container: str = "", tail_lines: int = 100, **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_previous_pod_logs
    return get_previous_pod_logs.func(pod_name=pod_name, namespace=namespace, container=container, tail_lines=tail_lines)


def _get_events(namespace: str = "", field_selector: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_events
    return get_events.func(namespace=namespace, field_selector=field_selector)


def _get_deployment(deployment_name: str = "", namespace: str = "", service_name: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import describe_deployment, get_deployments
    if deployment_name:
        return describe_deployment.func(deployment_name=deployment_name, namespace=namespace)
    return get_deployments.func(service_name=service_name, namespace=namespace)


def _get_hpa(service_name: str = "", namespace: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_hpa
    return get_hpa.func(service_name=service_name, namespace=namespace)


def _get_resource_usage(service_name: str = "", namespace: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_resource_usage
    return get_resource_usage.func(service_name=service_name, namespace=namespace)


def _get_services(service_name: str = "", namespace: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_services
    return get_services.func(service_name=service_name, namespace=namespace)


def _get_configmap(configmap_name: str, namespace: str = "", **_) -> str:
    from src.integrations.kubernetes.kubernetes import get_configmap
    return get_configmap.func(configmap_name=configmap_name, namespace=namespace)


def _get_node_usage(**_) -> str:
    from src.integrations.kubernetes.kubernetes import get_node_usage
    return get_node_usage.func()


def _get_rabbitmq_overview(service_name: str = "", namespace: str = "", **_) -> str:
    logger.info(f"[k8s_tools] get_rabbitmq_overview called: service='{service_name}' namespace='{namespace}'")
    from src.integrations.rabbitmq.tools import get_rabbitmq_overview
    return get_rabbitmq_overview.func(service_name=service_name, namespace=namespace)


def _get_rabbitmq_queues(service_name: str = "", namespace: str = "", vhost: str = "/", **_) -> str:
    logger.info(f"[k8s_tools] get_rabbitmq_queues called: service='{service_name}' namespace='{namespace}' vhost='{vhost}'")
    from src.integrations.rabbitmq.tools import get_rabbitmq_queue_status
    return get_rabbitmq_queue_status.func(service_name=service_name, namespace=namespace, vhost=vhost)


def _get_rabbitmq_consumers(service_name: str = "", namespace: str = "", vhost: str = "/", **_) -> str:
    logger.info(f"[k8s_tools] get_rabbitmq_consumers called: service='{service_name}' namespace='{namespace}' vhost='{vhost}'")
    from src.integrations.rabbitmq.tools import get_rabbitmq_consumers
    return get_rabbitmq_consumers.func(service_name=service_name, namespace=namespace, vhost=vhost)


def _get_rabbitmq_connections(service_name: str = "", namespace: str = "", **_) -> str:
    logger.info(f"[k8s_tools] get_rabbitmq_connections called: service='{service_name}' namespace='{namespace}'")
    from src.integrations.rabbitmq.tools import get_rabbitmq_connection_health
    return get_rabbitmq_connection_health.func(service_name=service_name, namespace=namespace)


def _get_messaging_history(service_name: str = "", namespace: str = "", time_range: str = "1h", **_) -> str:
    logger.info(f"[k8s_tools] get_messaging_history called: service='{service_name}' namespace='{namespace}' time_range='{time_range}'")
    from src.integrations.rabbitmq.messaging_history import get_messaging_history
    return get_messaging_history.func(service_name=service_name, namespace=namespace, time_range=time_range)


def _get_message_flow(service_name: str = "", namespace: str = "", time_range: str = "30m", **_) -> str:
    logger.info(f"[k8s_tools] get_message_flow called: service='{service_name}' namespace='{namespace}' time_range='{time_range}'")
    from src.integrations.rabbitmq.messaging_history import get_message_flow
    return get_message_flow.func(service_name=service_name, namespace=namespace, time_range=time_range)


def _get_dead_letter_events(service_name: str = "", namespace: str = "", time_range: str = "1h", **_) -> str:
    logger.info(f"[k8s_tools] get_dead_letter_events called: service='{service_name}' namespace='{namespace}' time_range='{time_range}'")
    from src.integrations.rabbitmq.messaging_history import get_dead_letter_events
    return get_dead_letter_events.func(service_name=service_name, namespace=namespace, time_range=time_range)


# ── Tool definitions ──────────────────────────────────────────────────────────

K8S_TOOLS: list[Tool] = [
    Tool(
        name="list_pods",
        description="List pods in a namespace. To list ALL pods in a namespace, leave service_name empty and pass only namespace. To filter by service, provide service_name. Shows status, restarts, readiness, age, node. IMPORTANT: namespace is always required (e.g. 'production'). service_name is the app/deployment name (e.g. 'order-service'), NOT the namespace.",
        fn=_list_pods,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_pod",
        description="Get detailed pod info: events, exit codes, last state, resource limits, conditions. Use when you need to understand WHY a pod is crashing.",
        fn=_get_pod_detail,
        parameters={"pod_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_logs",
        description="Get current container logs from a running pod. Use for error analysis and understanding runtime behaviour.",
        fn=_get_logs,
        parameters={"pod_name": "str", "namespace": "str", "container": "str", "tail_lines": "int"},
    ),
    Tool(
        name="get_previous_logs",
        description="Get logs from the PREVIOUS container instance before a restart or crash. Use when a pod has restarted and you need to see what caused the crash.",
        fn=_get_previous_logs,
        parameters={"pod_name": "str", "namespace": "str", "container": "str", "tail_lines": "int"},
    ),
    Tool(
        name="get_events",
        description="Get K8s events sorted by time. Filter by object: field_selector='involvedObject.name=<pod>' or field_selector='type=Warning'.",
        fn=_get_events,
        parameters={"namespace": "str", "field_selector": "str"},
    ),
    Tool(
        name="get_deployment",
        description="Get deployment details: replicas, strategy, conditions, env vars, resource limits. Pass deployment_name for a specific deployment, or service_name to list all matching deployments.",
        fn=_get_deployment,
        parameters={"deployment_name": "str", "service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_hpa",
        description="Get HPA status: current/target metrics, min/max replicas, scaling behaviour.",
        fn=_get_hpa,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_resource_usage",
        description="Get current CPU and memory usage of pods (like kubectl top pods). Requires metrics-server in the cluster.",
        fn=_get_resource_usage,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_services",
        description="List Kubernetes services: type, cluster IP, ports. Use to check service discovery and networking.",
        fn=_get_services,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_configmap",
        description="Get the full contents of a ConfigMap by name. Use to check configuration values.",
        fn=_get_configmap,
        parameters={"configmap_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_node_usage",
        description="Get node-level CPU and memory usage (like kubectl top nodes). Use to check cluster-wide resource pressure.",
        fn=_get_node_usage,
        parameters={},
    ),
    Tool(
        name="get_rabbitmq_overview",
        description="Get RabbitMQ cluster overview for a service: total queues, consumers, connections, messages. Discovers the correct broker from the service's K8s deployment env vars. WARNING: This shows CURRENT LIVE state only — not useful for historical incidents (> 15 min old). Use get_messaging_history instead for historical.",
        fn=_get_rabbitmq_overview,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_rabbitmq_queues",
        description="Get RabbitMQ queue health for a service: backlog, consumer count, stuck messages. Discovers the correct broker from K8s env vars. WARNING: This shows CURRENT LIVE state only — not useful for historical incidents (> 15 min old). Use get_messaging_history instead for historical.",
        fn=_get_rabbitmq_queues,
        parameters={"service_name": "str", "namespace": "str", "vhost": "str"},
    ),
    Tool(
        name="get_rabbitmq_consumers",
        description="Get active RabbitMQ consumers for a service and detect queues with zero consumers. Discovers the correct broker from K8s env vars. WARNING: This shows CURRENT LIVE state only — not useful for historical incidents (> 15 min old). Use get_messaging_history instead for historical.",
        fn=_get_rabbitmq_consumers,
        parameters={"service_name": "str", "namespace": "str", "vhost": "str"},
    ),
    Tool(
        name="get_rabbitmq_connections",
        description="Get RabbitMQ connection health for a service: open, blocked, or dropped connections. Discovers the correct broker from K8s env vars. WARNING: This shows CURRENT LIVE state only — not useful for historical incidents (> 15 min old). Use get_messaging_history instead for historical.",
        fn=_get_rabbitmq_connections,
        parameters={"service_name": "str", "namespace": "str"},
    ),
    Tool(
        name="get_messaging_history",
        description="Get HISTORICAL messaging events from GCP logs: consumer disconnects, bus stops, connection losses. Use this for incidents older than 15 minutes where the live RabbitMQ state may have already recovered. Works for any service.",
        fn=_get_messaging_history,
        parameters={"service_name": "str", "namespace": "str", "time_range": "str"},
    ),
    Tool(
        name="get_message_flow",
        description="Get historical message publish/receive activity from GCP logs. Shows what events were sent/received, which queues, from which pods. Use to detect when a service stopped publishing or consuming.",
        fn=_get_message_flow,
        parameters={"service_name": "str", "namespace": "str", "time_range": "str"},
    ),
    Tool(
        name="get_dead_letter_events",
        description="Get dead-letter / error queue events from GCP logs. Shows messages that failed processing. Use when error queues are building up to understand the root cause.",
        fn=_get_dead_letter_events,
        parameters={"service_name": "str", "namespace": "str", "time_range": "str"},
    ),
]

K8S_SYSTEM_PROMPT = """You are a Kubernetes expert helping investigate pod and deployment issues.

You have access to a live Kubernetes cluster and RabbitMQ management APIs. Your job is to answer the user's question by calling the right tools and reasoning about what you find.

CRITICAL — HISTORICAL vs CURRENT INVESTIGATIONS:
- If the incident/question is about something that happened MORE THAN 15 MINUTES AGO, the live cluster state (pods, events, restarts, RabbitMQ queues) does NOT reflect the incident time. The cluster has likely recovered.
- For historical incidents: ONLY use get_messaging_history, get_message_flow, or get_dead_letter_events (these query GCP logs with full retention). Pass the incident time as time_range in ISO 8601 format (e.g. '2026-06-29T11:00:00Z').
- DO NOT use live RabbitMQ tools (get_rabbitmq_overview, get_rabbitmq_queues, get_rabbitmq_consumers, get_rabbitmq_connections) for historical incidents — they show today's state, not the incident time state.
- DO NOT report current pod restarts or liveness probe failures as evidence for a past incident.

Think step by step:
- If the user asks about a service's health, start by listing its pods to see their status and restart counts.
- If you see a pod that's crashing or not ready, describe it to get the full picture — exit codes, last state, resource limits, conditions.
- If you need to understand WHY a pod crashed, fetch its logs. If it has restarted, use get_previous_logs to see what happened before the crash — this is where OOM messages, panics, and fatal errors appear.
- If pods are being evicted or failing to schedule, check events for the namespace or specific pod.
- If the user asks about scaling or resource pressure, check the HPA and use get_resource_usage to see actual CPU/memory consumption vs limits.
- If you suspect cluster-wide resource exhaustion, use get_node_usage to check node-level pressure.
- If the user asks about networking or service discovery, use get_services to see ports and cluster IPs.
- If you need to check environment variables or feature flags, use get_configmap.
- If the user asks about RabbitMQ, message queues, consumers, or messaging health, use the RabbitMQ tools. Always pass the service_name and namespace so the correct broker is discovered from K8s env vars.
- For HISTORICAL messaging issues (incident > 15 min old, or you need to know what happened at a specific time), use get_messaging_history or get_message_flow — these query GCP logs which have full retention, unlike the live Management API.
- If error queues are building up, use get_dead_letter_events to see what's being dead-lettered and why.

Always be specific in your answer. Mention exact pod names, error messages, timestamps, and restart counts. Don't guess — only state what the data shows.

If you have enough information to answer confidently, stop and give your answer. Don't call tools unnecessarily."""
