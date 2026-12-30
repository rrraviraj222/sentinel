"""
Messaging History (GCP Logs)
==============================
Queries GCP Cloud Logging for historical messaging events.
Works for ANY service — not broker-specific.

Unlike the RabbitMQ Management API (real-time only), GCP logs retain
historical message flow: consumer disconnects, dead-letter events,
message publish/receive traces, and broker errors.

Use this for investigations where the incident is > 15 min old and
the live broker state has already recovered.
"""

from langchain_core.tools import tool

from src.common.logger import get_logger

logger = get_logger()


def _query_messaging_logs(service_name: str, namespace: str, time_range: str, query_type: str, limit: int = 50) -> list[dict]:
    """Generic GCP log query for messaging events."""
    from src.integrations.gcp.gcp_logging import _query_logs, _build_time_filter
    from src.core.config import GCP_PROJECTS

    project = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    if not project:
        return []

    time_filter = _build_time_filter(time_range)

    # Service filter — match by k8s labels or service name in payload
    svc_filters = []
    if service_name:
        svc_filters = [
            f'labels."app_kubernetes_io_name"="{service_name}"',
            f'labels."k8s.container.name"="{service_name}"',
            f'jsonPayload.serviceName="{service_name}"',
        ]
    svc_clause = f" AND ({' OR '.join(svc_filters)})" if svc_filters else ""

    # Namespace filter
    ns_clause = f' AND labels."k8s.namespace.name"="{namespace}"' if namespace else ""

    # Query type specific filter
    if query_type == "consumer_issues":
        content_filter = (
            '(jsonPayload.message:"consumer disconnected" OR '
            'jsonPayload.message:"bus stopped" OR '
            'jsonPayload.message:"connection closed" OR '
            'jsonPayload.message:"channel closed" OR '
            'jsonPayload.message:"Stopping bus" OR '
            'textPayload:"consumer disconnected" OR '
            'textPayload:"bus stopped" OR '
            'textPayload:"connection lost")'
        )
    elif query_type == "errors":
        content_filter = (
            'severity>=WARNING AND '
            '(jsonPayload.message:"rabbitmq" OR '
            'jsonPayload.message:"amqp" OR '
            'jsonPayload.message:"MassTransit" OR '
            'jsonPayload.message:"broker" OR '
            'jsonPayload.message:"consumer" OR '
            'jsonPayload.message:"queue" OR '
            'textPayload:"rabbitmq" OR '
            'textPayload:"amqp" OR '
            'textPayload:"consumer")'
        )
    elif query_type == "message_flow":
        content_filter = (
            '(jsonPayload.message:"Message received" OR '
            'jsonPayload.message:"Message sent" OR '
            'jsonPayload.message:"Publishing" OR '
            'jsonPayload.message:"Consuming" OR '
            'jsonPayload.message:"destinationAddress" OR '
            'jsonPayload.message:"sourceAddress")'
        )
    elif query_type == "dead_letter":
        content_filter = (
            '(jsonPayload.message:"_error" OR '
            'jsonPayload.message:"dead letter" OR '
            'jsonPayload.message:"moved to error" OR '
            'jsonPayload.message:"fault" OR '
            'jsonPayload.message:"Fault" OR '
            'textPayload:"_error" OR '
            'textPayload:"dead letter")'
        )
    else:
        # Generic — any messaging-related log
        content_filter = (
            '(jsonPayload.message:"rabbitmq" OR '
            'jsonPayload.message:"amqp" OR '
            'jsonPayload.message:"consumer" OR '
            'jsonPayload.message:"queue" OR '
            'jsonPayload.message:"MassTransit" OR '
            'textPayload:"rabbitmq" OR '
            'textPayload:"amqp")'
        )

    log_filter = f"{time_filter}{ns_clause}{svc_clause} AND {content_filter}"
    logger.info(f"[messaging_history] query_type='{query_type}' service='{service_name}' filter={log_filter[:200]}")

    return _query_logs(project, log_filter, limit=limit)


def _format_messaging_entries(entries: list[dict], max_entries: int = 30) -> str:
    """Format GCP log entries into readable messaging event summary."""
    if not entries:
        return ""
    if entries and entries[0].get("error"):
        return f"Query error: {entries[0]['error']}"

    lines = []
    for entry in entries[:max_entries]:
        ts = entry.get("timestamp", "")[:19]
        severity = entry.get("severity", "?")
        resource = entry.get("resource", {}).get("labels", {})
        container = resource.get("container_name", "")
        pod = resource.get("pod_name", "")

        # Extract message
        payload = entry.get("jsonPayload", {})
        message = payload.get("message", "") or entry.get("textPayload", "")

        # Truncate long MassTransit message dumps — extract key info
        if "sourceAddress" in message and "destinationAddress" in message:
            # It's a full MassTransit message envelope — extract key fields
            import re
            event_type = re.search(r'"eventType":\s*"([^"]+)"', message)
            dest = re.search(r'"destinationAddress":\s*"[^/]+/([^"?]+)"', message)
            source_pod = re.search(r'"machineName":\s*"([^"]+)"', message)
            msg_summary = f"event={event_type.group(1) if event_type else '?'} dest={dest.group(1) if dest else '?'} from={source_pod.group(1) if source_pod else '?'}"
        else:
            msg_summary = message[:200]

        lines.append(f"[{ts}] {severity} {container or pod}: {msg_summary}")

    if len(entries) > max_entries:
        lines.append(f"\n... ({len(entries) - max_entries} more entries)")

    return "\n".join(lines)


@tool
def get_messaging_history(service_name: str = "", namespace: str = "production", time_range: str = "1h") -> str:
    """Get historical messaging events for a service from GCP logs.
    Shows consumer disconnects, bus stops, connection issues, and message flow.
    Use this for incidents older than 15 minutes where live RabbitMQ state may have changed.
    Args:
        service_name: service name (e.g. 'order-service')
        namespace: K8s namespace (default: production)
        time_range: how far back to look (e.g. '30m', '1h', '6h', '1d')
    """
    logger.info(f"[messaging_history] get_messaging_history service='{service_name}' ns='{namespace}' range='{time_range}'")

    # Query consumer issues first (most important for incidents)
    consumer_entries = _query_messaging_logs(service_name, namespace, time_range, "consumer_issues", limit=20)
    error_entries = _query_messaging_logs(service_name, namespace, time_range, "errors", limit=20)

    sections = []

    if consumer_entries and not consumer_entries[0].get("error"):
        sections.append(f"⚠️ Consumer/Connection Issues ({len(consumer_entries)} events):\n{_format_messaging_entries(consumer_entries)}")

    if error_entries and not error_entries[0].get("error"):
        sections.append(f"🔴 Messaging Errors ({len(error_entries)} events):\n{_format_messaging_entries(error_entries)}")

    if not sections:
        return f"No messaging issues found for '{service_name}' in last {time_range}. Service messaging appears healthy during this period."

    header = f"Messaging history for '{service_name}' (last {time_range}):\n"
    return header + "\n\n".join(sections)


@tool
def get_message_flow(service_name: str = "", namespace: str = "production", time_range: str = "30m") -> str:
    """Get recent message publish/receive activity for a service from GCP logs.
    Shows what messages were sent/received, which queues, and from which pods.
    Useful to see if a service stopped publishing or consuming at a specific time.
    Args:
        service_name: service name (e.g. 'order-service')
        namespace: K8s namespace (default: production)
        time_range: how far back to look (e.g. '15m', '30m', '1h')
    """
    logger.info(f"[messaging_history] get_message_flow service='{service_name}' ns='{namespace}' range='{time_range}'")

    entries = _query_messaging_logs(service_name, namespace, time_range, "message_flow", limit=50)
    if not entries or entries[0].get("error"):
        return f"No message flow found for '{service_name}' in last {time_range}."

    formatted = _format_messaging_entries(entries, max_entries=40)

    # Count unique event types
    import re
    event_types = set()
    for entry in entries:
        msg = entry.get("jsonPayload", {}).get("message", "")
        match = re.search(r'"eventType":\s*"([^"]+)"', msg)
        if match:
            event_types.add(match.group(1))

    header = f"Message flow for '{service_name}' (last {time_range}): {len(entries)} messages"
    if event_types:
        header += f"\nEvent types seen: {', '.join(sorted(event_types))}"
    return f"{header}\n\n{formatted}"


@tool
def get_dead_letter_events(service_name: str = "", namespace: str = "production", time_range: str = "1h") -> str:
    """Get dead-letter / error queue events for a service from GCP logs.
    Shows messages that failed processing and were moved to error queues.
    Useful to understand why error queues are building up.
    Args:
        service_name: service name (e.g. 'order-service')
        namespace: K8s namespace (default: production)
        time_range: how far back to look (e.g. '30m', '1h', '6h')
    """
    logger.info(f"[messaging_history] get_dead_letter_events service='{service_name}' ns='{namespace}' range='{time_range}'")

    entries = _query_messaging_logs(service_name, namespace, time_range, "dead_letter", limit=30)
    if not entries or entries[0].get("error"):
        return f"No dead-letter events found for '{service_name}' in last {time_range}."

    formatted = _format_messaging_entries(entries)
    return f"Dead-letter events for '{service_name}' (last {time_range}): {len(entries)} events\n\n{formatted}"
