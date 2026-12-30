"""
RabbitMQ Analyzer
==================
Fetches RabbitMQ queue/consumer state and produces structured EvidenceItems.
Uses a single LLM call to classify findings — no keyword matching.

Output format matches the rest of the evidence pipeline:
{
    "source": "rabbitmq",
    "signal_type": "consumer_disconnected|queue_backlog|connection_lost|...",
    "service": str,
    "severity": "warning|critical",
    "summary": str,
    "confidence": float,
    "failure_category": str,
    "failure_role": "ROOT_CAUSE|PROPAGATION|SYMPTOM|NOISE",
    "failure_score": float,
}
"""

from __future__ import annotations

from pydantic import BaseModel, Field
from typing import Literal

from src.common.logger import get_logger

logger = get_logger()


# ── LLM schema ────────────────────────────────────────────────────────────────

class _RabbitMQFinding(BaseModel):
    signal_type: str = Field(
        description="Specific signal: consumer_disconnected, queue_backlog, "
                    "connection_lost, zero_consumers_with_backlog, "
                    "messages_unacknowledged_stuck, broker_unreachable, healthy"
    )
    severity: Literal["info", "warning", "critical"]
    failure_category: Literal[
        "CONSUMER_DEATH", "BACKPRESSURE", "RETRY_STORM",
        "DEPENDENCY_UNAVAILABLE", "RESOURCE_EXHAUSTION", "UNKNOWN"
    ]
    failure_role: Literal["ROOT_CAUSE", "PROPAGATION", "SYMPTOM", "NOISE", "UNKNOWN"]
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str = Field(description="One sentence explaining what this finding means for the incident")
    affected_queues: list[str] = Field(default_factory=list)


class _RabbitMQAnalysis(BaseModel):
    findings: list[_RabbitMQFinding]
    overall_health: Literal["healthy", "degraded", "critical"]
    root_cause_hypothesis: str = Field(
        description="One sentence: if RabbitMQ is involved in the incident, what is the most likely causal role?"
    )


_ANALYZE_PROMPT = """You are an SRE analyzing RabbitMQ state during a production incident.

Given the current queue, consumer, and connection data, identify failure signals that
could explain or contribute to the service being down.

Focus on:
- Queues with zero consumers but messages waiting (consumer_disconnected or consumer_death)
- Growing backlog (messages_ready increasing, consumers not keeping up)
- Messages stuck unacknowledged (consumer processing failure or OOM causing slow consumer)
- Lost connections (connection_lost, broker_unreachable)
- Idle queues that should be active

For each finding classify:
- signal_type: the specific failure mode observed
- severity: info/warning/critical
- failure_category: what type of infrastructure failure this represents
- failure_role: ROOT_CAUSE if this explains why the service failed,
  PROPAGATION if it amplifies another failure, SYMPTOM if it's a downstream effect,
  NOISE if unrelated
- confidence: 0.0-1.0 how certain you are

Service context: {service}
Incident time: {incident_time}

RabbitMQ state:
{state}"""


# ── Public API ────────────────────────────────────────────────────────────────

def analyze_rabbitmq_for_incident(
    service_name: str,
    incident_time: str = "",
    vhost: str | None = None,
    namespace: str = "",
) -> list[dict]:
    """
    Fetch RabbitMQ state and return a list of EvidenceItem dicts.
    Discovers broker connection from K8s deployment env vars.
    Returns empty list if RabbitMQ is not configured or unreachable.

    NOTE: Only useful for live/recent incidents (< ~15 min). The Management API
    shows current state only. For historical incidents, consumer disconnect
    evidence comes from GCP logs at WARNING level, not from this function.
    """
    from src.integrations.rabbitmq.client import (
        discover_broker_for_service, _conn_from_env,
        is_available, get_overview, get_queues, get_consumers, get_connections
    )

    # Discover connection from K8s env vars first, fall back to global env
    conn = discover_broker_for_service(service_name, namespace) if namespace else {}
    if not conn:
        conn = _conn_from_env()
        logger.info(f"[rabbitmq] using global env vars for {service_name}")

    if not is_available(conn):
        logger.info(f"[rabbitmq] management API not reachable at {conn.get('host')} — skipping")
        return []

    # Collect raw state
    overview = get_overview(conn)
    queues = get_queues(conn, vhost)
    consumers = get_consumers(conn, vhost)
    connections = get_connections(conn)

    state_summary = _build_state_summary(overview, queues, consumers, connections)
    logger.info(
        f"[rabbitmq] fetched state: queues={len(queues)} consumers={len(consumers)} "
        f"connections={len(connections)}"
    )

    if not queues and not consumers:
        logger.info("[rabbitmq] no queues or consumers found — nothing to analyze")
        return []

    # LLM analysis
    try:
        analysis = _llm_analyze(service_name, incident_time, state_summary)
    except Exception as e:
        logger.warning(f"[rabbitmq] LLM analysis failed: {e}")
        return _fallback_analysis(queues, consumers, service_name)

    # Convert to EvidenceItem format
    evidence = []
    for f in analysis.findings:
        if f.signal_type == "healthy" or f.failure_role == "NOISE":
            continue
        evidence.append({
            "source":           "rabbitmq",
            "signal_type":      f.signal_type,
            "signal":           f.signal_type,
            "service":          service_name,
            "severity":         f.severity,
            "summary":          f.summary,
            "description":      f.summary,
            "issue":            f.summary,
            "confidence":       f.confidence,
            "failure_category": f.failure_category,
            "failure_role":     f.failure_role,
            "failure_score":    f.confidence,
            "affected_queues":  f.affected_queues,
            "overall_health":   analysis.overall_health,
            "root_cause_hypothesis": analysis.root_cause_hypothesis,
        })
        logger.info(
            f"[rabbitmq] finding: signal={f.signal_type} role={f.failure_role} "
            f"severity={f.severity} confidence={f.confidence:.2f} queues={f.affected_queues}"
        )

    return evidence


def _llm_analyze(service: str, incident_time: str, state_summary: str) -> _RabbitMQAnalysis:
    from langchain_core.prompts import ChatPromptTemplate
    from src.core.llm import get_chat_llm

    prompt = ChatPromptTemplate.from_messages([
        ("system", _ANALYZE_PROMPT),
        ("human", "Analyze the RabbitMQ state and identify incident-relevant findings."),
    ])
    llm = get_chat_llm().with_structured_output(_RabbitMQAnalysis)
    return (prompt | llm).invoke({
        "service": service,
        "incident_time": incident_time or "unknown",
        "state": state_summary,
    })


def _build_state_summary(
    overview: dict,
    queues: list[dict],
    consumers: list[dict],
    connections: list[dict],
) -> str:
    lines = []

    lines.append(f"=== Cluster Overview ===")
    lines.append(
        f"Total: queues={overview.get('total_queues', 0)} "
        f"consumers={overview.get('total_consumers', 0)} "
        f"connections={overview.get('total_connections', 0)}"
    )
    lines.append(
        f"Messages: ready={overview.get('messages_ready', 0)} "
        f"unacked={overview.get('messages_unacknowledged', 0)} "
        f"total={overview.get('messages_total', 0)}"
    )

    lines.append(f"\n=== Queue Detail ({len(queues)} queues) ===")
    for q in sorted(queues, key=lambda x: x["messages"], reverse=True)[:20]:
        lines.append(
            f"  {q['name']}: ready={q['messages_ready']} unacked={q['messages_unacknowledged']} "
            f"consumers={q['consumers']} state={q['state']} "
            f"util={q.get('consumer_utilisation', 'n/a')}"
        )

    zero_consumer = [q for q in queues if q["consumers"] == 0 and q["messages"] > 0]
    if zero_consumer:
        lines.append(f"\n=== Queues with NO consumers but messages waiting ({len(zero_consumer)}) ===")
        for q in zero_consumer:
            lines.append(f"  {q['name']}: {q['messages']} messages")

    lines.append(f"\n=== Active Consumers ({len(consumers)}) ===")
    for c in consumers[:10]:
        lines.append(f"  {c['queue']} <- {c['consumer_tag']} active={c['active']}")

    blocked = [c for c in connections if c["state"] in ("blocked", "blocking", "closed")]
    if blocked:
        lines.append(f"\n=== Problematic Connections ({len(blocked)}) ===")
        for c in blocked[:5]:
            lines.append(f"  {c['name']} state={c['state']}")

    return "\n".join(lines)


def _fallback_analysis(
    queues: list[dict],
    consumers: list[dict],
    service_name: str,
) -> list[dict]:
    """Deterministic fallback when LLM is unavailable."""
    evidence = []
    zero_consumer = [q for q in queues if q["consumers"] == 0 and q["messages"] > 0]
    if zero_consumer:
        names = [q["name"] for q in zero_consumer[:5]]
        evidence.append({
            "source":           "rabbitmq",
            "signal_type":      "zero_consumers_with_backlog",
            "signal":           "zero_consumers_with_backlog",
            "service":          service_name,
            "severity":         "critical",
            "summary":          f"Queues {names} have messages waiting but zero consumers",
            "description":      f"Queues {names} have messages waiting but zero consumers",
            "issue":            f"RabbitMQ consumer disconnected — {len(zero_consumer)} queues without consumers",
            "confidence":       0.85,
            "failure_category": "CONSUMER_DEATH",
            "failure_role":     "ROOT_CAUSE",
            "failure_score":    0.85,
            "affected_queues":  names,
        })
    return evidence
