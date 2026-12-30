"""
RabbitMQ Read-Only Tools
=========================
LangChain tools for the knowledge/gcp agent to call RabbitMQ checks.
READ-ONLY — no mutations.
"""

from langchain_core.tools import tool

from src.common.logger import get_logger

logger = get_logger()


def _resolve_conn(service_name: str = "", namespace: str = "") -> dict:
    """Resolve broker connection: K8s discovery first, then global env fallback."""
    from src.integrations.rabbitmq.client import discover_broker_for_service, _conn_from_env

    if service_name and namespace:
        logger.info(f"[rabbitmq.tools] resolving conn for service='{service_name}' namespace='{namespace}'")
        conn = discover_broker_for_service(service_name, namespace)
        if conn:
            logger.info(f"[rabbitmq.tools] using discovered broker host={conn.get('host')} port={conn.get('port')} user={conn.get('user')} vhost={conn.get('vhost')} for service='{service_name}' namespace='{namespace}'")
            return conn
        logger.info(f"[rabbitmq.tools] no K8s broker found for service='{service_name}' namespace='{namespace}', falling back to global env")
    elif service_name and not namespace:
        logger.warning(f"[rabbitmq.tools] service_name='{service_name}' provided but namespace is EMPTY — cannot discover broker from K8s, using global env fallback")
    else:
        logger.info("[rabbitmq.tools] no service_name provided, using global env fallback")

    fallback = _conn_from_env()
    logger.info(f"[rabbitmq.tools] env fallback: host={fallback.get('host')} port={fallback.get('port')} user={fallback.get('user')} vhost={fallback.get('vhost')}")
    return fallback


@tool
def get_rabbitmq_overview(service_name: str = "", namespace: str = "") -> str:
    """Get RabbitMQ cluster overview: total queues, consumers, connections, messages.
    Args:
        service_name: optional service name to discover the correct broker from K8s env vars
        namespace: K8s namespace of the service (e.g. production)
    """
    from src.integrations.rabbitmq.client import get_overview, is_available
    conn = _resolve_conn(service_name, namespace)
    if not is_available(conn):
        return "RabbitMQ management API is not reachable. Check RABBITMQ_HOST and credentials."
    data = get_overview(conn)
    if not data:
        return "RabbitMQ overview returned empty response."
    return (
        f"RabbitMQ cluster: {data.get('cluster_name')} v{data.get('rabbitmq_version')}\n"
        f"Queues: {data['total_queues']} | Consumers: {data['total_consumers']} | "
        f"Connections: {data['total_connections']} | Channels: {data['total_channels']}\n"
        f"Messages ready: {data['messages_ready']} | "
        f"Unacknowledged: {data['messages_unacknowledged']} | "
        f"Total: {data['messages_total']}"
    )


@tool
def get_rabbitmq_queue_status(service_name: str = "", namespace: str = "", vhost: str = "/") -> str:
    """
    Get health status of all RabbitMQ queues in a vhost.
    Shows backlog, consumer count, and idle queues.
    Args:
        service_name: optional service name to discover the correct broker from K8s env vars
        namespace: K8s namespace of the service (e.g. production)
        vhost: RabbitMQ vhost (default: /)
    """
    from src.integrations.rabbitmq.client import get_queues, is_available
    conn = _resolve_conn(service_name, namespace)
    if not is_available(conn):
        return "RabbitMQ management API is not reachable."
    queues = get_queues(conn, vhost)
    if not queues:
        return f"No queues found in vhost '{vhost}'."

    lines = [f"Queue status for vhost '{vhost}' ({len(queues)} queues):\n"]
    for q in sorted(queues, key=lambda x: x["messages"], reverse=True):
        status = "⚠️ NO_CONSUMERS" if q["consumers"] == 0 and q["messages"] > 0 else \
                 "🔴 BACKLOG" if q["messages_ready"] > 100 else \
                 "🟡 STUCK" if q["messages_unacknowledged"] > 50 else "✅ OK"
        lines.append(
            f"  {status} {q['name']}: "
            f"ready={q['messages_ready']} unacked={q['messages_unacknowledged']} "
            f"consumers={q['consumers']} state={q['state']}"
        )
    return "\n".join(lines)


@tool
def get_rabbitmq_consumers(service_name: str = "", namespace: str = "", vhost: str = "/") -> str:
    """
    Get all active RabbitMQ consumers and their queue assignments.
    Args:
        service_name: optional service name to discover the correct broker from K8s env vars
        namespace: K8s namespace of the service (e.g. production)
        vhost: RabbitMQ vhost (default: /)
    """
    from src.integrations.rabbitmq.client import get_consumers, get_queues, is_available
    conn = _resolve_conn(service_name, namespace)
    if not is_available(conn):
        return "RabbitMQ management API is not reachable."

    consumers = get_consumers(conn, vhost)
    queues = get_queues(conn, vhost)

    # Find queues with zero consumers
    zero_consumer_queues = [q for q in queues if q["consumers"] == 0 and q["messages"] > 0]

    lines = [f"Active consumers: {len(consumers)}"]
    for c in consumers[:20]:
        lines.append(f"  Queue: {c['queue']} | Tag: {c['consumer_tag']} | Active: {c['active']}")

    if zero_consumer_queues:
        lines.append(f"\n⚠️ Queues with messages but NO consumers ({len(zero_consumer_queues)}):")
        for q in zero_consumer_queues:
            lines.append(f"  {q['name']}: {q['messages']} messages waiting")

    return "\n".join(lines)


@tool
def get_rabbitmq_connection_health(service_name: str = "", namespace: str = "") -> str:
    """Get RabbitMQ connection and channel health — detects dropped/lost connections.
    Args:
        service_name: optional service name to discover the correct broker from K8s env vars
        namespace: K8s namespace of the service (e.g. production)
    """
    from src.integrations.rabbitmq.client import get_connections, get_channels, is_available
    conn = _resolve_conn(service_name, namespace)
    if not is_available(conn):
        return "RabbitMQ management API is not reachable."

    connections = get_connections(conn)
    channels = get_channels(conn)

    blocked = [c for c in connections if c["state"] in ("blocked", "blocking", "closed")]
    lines = [
        f"Connections: {len(connections)} open, {len(blocked)} blocked/closed",
        f"Channels: {len(channels)} open",
    ]
    if blocked:
        lines.append("\n⚠️ Problematic connections:")
        for c in blocked[:10]:
            lines.append(f"  {c['name']} state={c['state']} vhost={c['vhost']}")

    return "\n".join(lines)
