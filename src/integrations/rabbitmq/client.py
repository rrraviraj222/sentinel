"""
RabbitMQ Read-Only Client
==========================
Calls the RabbitMQ Management HTTP API.
READ-ONLY — no mutations, no queue purges, no restarts.

Broker discovery is delegated to the credential resolver:
    src.intelligence.credentials.resolver.resolve_credential(service, namespace, "rabbitmq")

LIMITATION — Real-time only:
    The RabbitMQ Management API exposes CURRENT state (live queues, consumers,
    connections). It does NOT retain historical data. This integration is useful
    for live/active incidents (< ~15 min old) where queue backlog or consumer
    loss may still be visible.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

from src.common.logger import get_logger

logger = get_logger()

_TIMEOUT = 10


# ── Public helpers (used by resolver.py) ──────────────────────────────────────

def _parse_amqp_url(url: str) -> dict:
    """Parse amqp[s]://user:pass@host:port/vhost into components."""
    import re
    m = re.match(r"amqps?://(?:([^:@]+)(?::([^@]*))?@)?([^/:]+)(?::(\d+))?(?:/(.*))?$", url.strip())
    if not m:
        return {}
    return {"user": m.group(1) or "", "pass": m.group(2) or "", "host": m.group(3) or "",
            "port": m.group(4) or "", "vhost": m.group(5) or "/", "https": url.startswith("amqps")}


def _mask_cred(value: str) -> str:
    """Mask a credential value for safe logging."""
    if not value:
        return "<empty>"
    if len(value) <= 4:
        return "****"
    return value[:2] + "****" + value[-2:]


def _mgmt_port_for(amqp_port: str | int = "", is_aws: bool = False, is_https: bool = False) -> str:
    """Determine management API port from AMQP port / provider."""
    if is_aws or is_https:
        return "443"
    if str(amqp_port) == "5671":
        return "443"
    return "15672"


def _build_conn(host: str, port: str, user: str, password: str, vhost: str, use_https: bool) -> dict:
    """Build a standardized connection dict."""
    return {"host": host, "port": port, "user": user, "password": password, "vhost": vhost, "use_https": use_https}


# ── Broker discovery (delegates to resolver) ──────────────────────────────────

def discover_broker_for_service(service_name: str, namespace: str) -> dict:
    """
    Discover RabbitMQ broker connection for a service.
    Delegates entirely to the credential resolver.
    """
    from src.intelligence.credentials.resolver import resolve_credential
    result = resolve_credential(service_name, namespace, "rabbitmq")
    if result and result.get("host"):
        return result
    return {}


def _conn_from_env() -> dict:
    """Global env var fallback for local/dev use.
    
    Warns if using default credentials (localhost/guest).
    """
    host = os.getenv("RABBITMQ_HOST")
    user = os.getenv("RABBITMQ_USER")
    password = os.getenv("RABBITMQ_PASSWORD")
    
    # Warn if using defaults
    if not host or not user or not password:
        logger.warning(
            "[rabbitmq] Using default credentials — "
            "Set RABBITMQ_HOST, RABBITMQ_USER, RABBITMQ_PASSWORD for production"
        )
    
    return _build_conn(
        host=host or "localhost",
        port=os.getenv("RABBITMQ_MGMT_PORT", "15672"),
        user=user or "guest",
        password=password or "guest",
        vhost=os.getenv("RABBITMQ_VHOST", "/"),
        use_https=os.getenv("RABBITMQ_USE_HTTPS", "0") == "1",
    )


# ── HTTP client ───────────────────────────────────────────────────────────────

def _base_url(conn: dict) -> str:
    scheme = "https" if conn.get("use_https") else "http"
    return f"{scheme}://{conn['host']}:{conn['port']}/api"


def _get(path: str, conn: dict) -> list | dict | None:
    """Execute a GET against the RabbitMQ Management API. Returns None on error."""
    try:
        import requests
        url = f"{_base_url(conn)}{path}"
        resp = requests.get(url, auth=(conn["user"], conn["password"]), timeout=_TIMEOUT)
        if resp.status_code == 200:
            return resp.json()
        logger.warning(f"[rabbitmq] GET {url} returned {resp.status_code}")
        return None
    except Exception as e:
        logger.warning(f"[rabbitmq] GET {path} failed: {e}")
        return None


def is_available(conn: dict | None = None) -> bool:
    """Check if the RabbitMQ management API is reachable."""
    return _get("/overview", conn or _conn_from_env()) is not None


# ── Queue health ──────────────────────────────────────────────────────────────

def get_queues(conn: dict | None = None, vhost: str | None = None) -> list[dict]:
    """Return all queues in the vhost with health metrics."""
    c = conn or _conn_from_env()
    vhost = vhost or c.get("vhost", "/")
    result = _get(f"/queues/{quote(vhost, safe='')}", c)
    if not isinstance(result, list):
        return []
    return [
        {"name": q.get("name", ""), "vhost": q.get("vhost", ""), "state": q.get("state", "unknown"),
         "messages_ready": q.get("messages_ready", 0), "messages_unacknowledged": q.get("messages_unacknowledged", 0),
         "messages": q.get("messages", 0), "consumers": q.get("consumers", 0),
         "consumer_utilisation": q.get("consumer_utilisation"), "memory": q.get("memory", 0),
         "idle_since": q.get("idle_since"), "exclusive": q.get("exclusive", False), "durable": q.get("durable", True)}
        for q in result
    ]


def get_consumers(conn: dict | None = None, vhost: str | None = None) -> list[dict]:
    """Return all active consumers."""
    c = conn or _conn_from_env()
    vhost = vhost or c.get("vhost", "/")
    result = _get(f"/consumers/{quote(vhost, safe='')}", c)
    if not isinstance(result, list):
        return []
    return [
        {"queue": cs.get("queue", {}).get("name", ""), "consumer_tag": cs.get("consumer_tag", ""),
         "channel": cs.get("channel_details", {}).get("name", ""),
         "connection": cs.get("channel_details", {}).get("connection_name", ""),
         "ack_required": cs.get("ack_required", True), "active": cs.get("active", True),
         "prefetch_count": cs.get("prefetch_count", 0)}
        for cs in result
    ]


def get_connections(conn: dict | None = None) -> list[dict]:
    """Return all open connections."""
    c = conn or _conn_from_env()
    result = _get("/connections", c)
    if not isinstance(result, list):
        return []
    return [
        {"name": cx.get("name", ""), "state": cx.get("state", "unknown"), "vhost": cx.get("vhost", ""),
         "user": cx.get("user", ""), "channels": cx.get("channels", 0), "connected_at": cx.get("connected_at")}
        for cx in result
    ]


def get_channels(conn: dict | None = None) -> list[dict]:
    """Return all open channels."""
    c = conn or _conn_from_env()
    result = _get("/channels", c)
    if not isinstance(result, list):
        return []
    return [
        {"name": ch.get("name", ""), "state": ch.get("state", "unknown"), "vhost": ch.get("vhost", ""),
         "user": ch.get("user", ""), "prefetch_count": ch.get("prefetch_count", 0),
         "messages_unacknowledged": ch.get("messages_unacknowledged", 0),
         "connection_name": (ch.get("connection_details") or {}).get("name", "")}
        for ch in result
    ]


def get_overview(conn: dict | None = None) -> dict:
    """Return cluster-level overview."""
    c = conn or _conn_from_env()
    result = _get("/overview", c)
    if not isinstance(result, dict):
        return {}
    mq = result.get("queue_totals", {})
    obj = result.get("object_totals", {})
    return {
        "rabbitmq_version": result.get("rabbitmq_version", ""),
        "cluster_name": result.get("cluster_name", ""),
        "total_queues": obj.get("queues", 0), "total_consumers": obj.get("consumers", 0),
        "total_connections": obj.get("connections", 0), "total_channels": obj.get("channels", 0),
        "messages_ready": mq.get("messages_ready", 0), "messages_unacknowledged": mq.get("messages_unacknowledged", 0),
        "messages_total": mq.get("messages", 0),
    }
