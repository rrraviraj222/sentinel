"""
Neo4j Graph Persistence
========================
Persists runtime dependencies, incidents, failures, deployments,
blast radius, and causal relationships into Neo4j.

Gracefully degrades if Neo4j is unavailable — never crashes the RCA flow.
Requires: pip install neo4j
"""

import os
import time
from datetime import datetime, timezone
from threading import Thread

from src.common.logger import get_logger

logger = get_logger()

_driver = None
MAX_RETRIES = 2
RETRY_DELAY = 1.0


# ============================================================
# Connection Management
# ============================================================


def _get_driver():
    """Lazy-load Neo4j driver. Returns None if unavailable."""
    global _driver
    if _driver is not None:
        return _driver

    try:
        from neo4j import GraphDatabase

        uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
        user = os.getenv("NEO4J_USER", "neo4j")
        password = os.getenv("NEO4J_PASSWORD", "")

        if not password:
            return None

        _driver = GraphDatabase.driver(uri, auth=(user, password))
        _driver.verify_connectivity()
        logger.info(f"Neo4j connected: {uri}")
        return _driver

    except ImportError:
        logger.info("neo4j package not installed — graph persistence disabled")
        return None
    except Exception as e:
        logger.warning(f"Neo4j connection failed: {e}")
        return None


def is_available() -> bool:
    """Check if Neo4j is reachable."""
    return _get_driver() is not None


def _run(query: str, params: dict = None) -> list:
    """Execute Cypher query with retry. Returns [] on failure."""
    driver = _get_driver()
    if not driver:
        return []

    for attempt in range(MAX_RETRIES + 1):
        try:
            with driver.session() as session:
                result = session.run(query, params or {})
                return [record.data() for record in result]
        except Exception as e:
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY)
            else:
                logger.warning(f"Neo4j query failed after {MAX_RETRIES + 1} attempts: {e}")
                return []


def _run_async(query: str, params: dict = None) -> None:
    """Execute Cypher query in background thread. Fire-and-forget."""
    Thread(target=_run, args=(query, params), daemon=True).start()


# ============================================================
# Full Incident Persistence
# ============================================================


def save_incident_graph(state: dict) -> bool:
    """Persist complete investigation state to Neo4j.

    Creates all nodes and relationships from a single investigation.
    Runs asynchronously to avoid blocking the graph.
    """
    if not _get_driver():
        return False

    try:
        Thread(target=_persist_full_incident, args=(state,), daemon=True).start()
        return True
    except Exception as e:
        logger.warning(f"Failed to start Neo4j persistence: {e}")
        return False


def _persist_full_incident(state: dict) -> None:
    """Internal: persist all data from state."""
    try:
        parsed = state.get("parsed_input", {}) or {}
        service = parsed.get("service_name", "unknown")
        namespace = parsed.get("namespace", "unknown")
        fingerprint = state.get("incident_fingerprint", "")
        rca = state.get("rca_report", {}) or {}
        root_conf = state.get("root_cause_confidence", {}) or {}

        # 1. Incident node
        _save_incident_node(
            fingerprint=fingerprint,
            service=service,
            namespace=namespace,
            severity=state.get("severity", "unknown"),
            root_cause=rca.get("root_cause") or state.get("probable_root_cause", ""),
            summary=rca.get("summary", ""),
            confidence=root_conf.get("label", "low"),
            uncertainty=state.get("uncertainty_score", 1.0),
        )

        # 2. Runtime dependencies (CALLS + DEPENDS_ON)
        _save_runtime_dependencies(state.get("runtime_trace_edges", []))

        # 3. Failure propagation (FAILED_AFTER)
        _save_failure_propagation(state.get("failure_propagation", []), fingerprint)

        # 4. Blast radius (IMPACTS)
        _save_blast_radius(state.get("blast_radius", {}), fingerprint)

        # 5. Cascading failure paths (CAUSED_BY)
        _save_cascading_paths(state.get("cascading_failure_paths", []), fingerprint)

        # 6. Critical services
        _save_critical_services(state.get("critical_services", []))

        # 7. Timeline events (PART_OF_TRACE)
        _save_timeline(state.get("incident_timeline", []), fingerprint, service)

        # 8. Recommendations
        _save_recommendations(state.get("ranked_recommendations", []), fingerprint, service)

        logger.info(f"Neo4j: full incident persisted [{fingerprint[:12]}]")

    except Exception as e:
        logger.warning(f"Neo4j full persistence failed: {e}")


# ============================================================
# Individual Persistence Functions
# ============================================================


def _save_incident_node(
    fingerprint: str,
    service: str,
    namespace: str,
    severity: str,
    root_cause: str,
    summary: str,
    confidence: str,
    uncertainty: float,
) -> None:
    """Create/update Incident and Service nodes with AFFECTS relationship."""
    _run("""
        MERGE (s:Service {name: $service})
        SET s.namespace = $namespace,
            s.last_incident = $timestamp

        MERGE (i:Incident {fingerprint: $fingerprint})
        SET i.service = $service,
            i.namespace = $namespace,
            i.severity = $severity,
            i.root_cause = $root_cause,
            i.summary = $summary,
            i.confidence = $confidence,
            i.uncertainty = $uncertainty,
            i.timestamp = $timestamp

        MERGE (i)-[:AFFECTS]->(s)
    """, {
        "service": service,
        "namespace": namespace,
        "fingerprint": fingerprint,
        "severity": severity,
        "root_cause": str(root_cause)[:500],
        "summary": str(summary)[:500],
        "confidence": confidence,
        "uncertainty": uncertainty,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


def _save_runtime_dependencies(trace_edges: list[dict]) -> None:
    """Save runtime trace edges as CALLS and DEPENDS_ON relationships."""
    for edge in trace_edges[:50]:
        source = edge.get("source", "")
        target = edge.get("target", "")
        if not source or not target:
            continue

        _run("""
            MERGE (s1:Service {name: $source})
            MERGE (s2:Service {name: $target})

            MERGE (s1)-[c:CALLS]->(s2)
            SET c.latency_ms = $latency,
                c.has_errors = $has_errors,
                c.confidence = $confidence,
                c.endpoint = $endpoint,
                c.protocol = $protocol,
                c.updated_at = $timestamp

            MERGE (s1)-[d:DEPENDS_ON]->(s2)
            SET d.confidence = $confidence,
                d.source = 'runtime_trace',
                d.updated_at = $timestamp
        """, {
            "source": source,
            "target": target,
            "latency": edge.get("latency_ms", 0),
            "has_errors": edge.get("has_errors", False),
            "confidence": edge.get("confidence", 0.5),
            "endpoint": edge.get("endpoint", ""),
            "protocol": edge.get("protocol", ""),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })


def _save_failure_propagation(failures: list[dict], fingerprint: str) -> None:
    """Save failure propagation as FAILED_AFTER relationships."""
    for i in range(len(failures) - 1):
        current = failures[i]
        next_f = failures[i + 1]

        current_svc = current.get("service", "")
        next_svc = next_f.get("service", "")
        if not current_svc or not next_svc:
            continue

        _run("""
            MERGE (s1:Service {name: $current_svc})
            MERGE (s2:Service {name: $next_svc})

            MERGE (f1:Failure {service: $current_svc, incident: $fingerprint})
            SET f1.status = $current_status,
                f1.timestamp = $current_ts

            MERGE (f2:Failure {service: $next_svc, incident: $fingerprint})
            SET f2.status = $next_status,
                f2.timestamp = $next_ts

            MERGE (f2)-[:FAILED_AFTER]->(f1)
        """, {
            "current_svc": current_svc,
            "next_svc": next_svc,
            "fingerprint": fingerprint,
            "current_status": current.get("status", ""),
            "current_ts": current.get("timestamp", ""),
            "next_status": next_f.get("status", ""),
            "next_ts": next_f.get("timestamp", ""),
        })


def _save_blast_radius(blast: dict, fingerprint: str) -> None:
    """Save blast radius as IMPACTS relationships."""
    if not isinstance(blast, dict):
        return

    source = blast.get("source_service", "")
    impacted = blast.get("impacted_services", {})

    if not source or not isinstance(impacted, dict):
        return

    for target, data in list(impacted.items())[:20]:
        depth = data.get("depth", 0) if isinstance(data, dict) else 0
        impact_score = data.get("impact_score", 0) if isinstance(data, dict) else 0

        _run("""
            MERGE (s1:Service {name: $source})
            MERGE (s2:Service {name: $target})
            MERGE (s1)-[r:IMPACTS]->(s2)
            SET r.depth = $depth,
                r.impact_score = $impact_score,
                r.incident = $fingerprint
        """, {
            "source": source,
            "target": target,
            "depth": depth,
            "impact_score": impact_score,
            "fingerprint": fingerprint,
        })


def _save_cascading_paths(cascading: list[dict], fingerprint: str) -> None:
    """Save cascading failure paths as CAUSED_BY chains."""
    for cascade in cascading[:5]:
        chain = cascade.get("chain", [])
        for i in range(len(chain) - 1):
            upstream = chain[i]
            downstream = chain[i + 1]

            _run("""
                MERGE (s1:Service {name: $upstream})
                MERGE (s2:Service {name: $downstream})
                MERGE (s2)-[r:CAUSED_BY]->(s1)
                SET r.incident = $fingerprint,
                    r.depth = $depth
            """, {
                "upstream": upstream,
                "downstream": downstream,
                "fingerprint": fingerprint,
                "depth": i + 1,
            })


def _save_critical_services(critical: list[dict]) -> None:
    """Mark critical services in the graph."""
    for svc in critical[:10]:
        name = svc.get("service", "")
        if not name:
            continue

        _run("""
            MERGE (s:Service {name: $name})
            SET s.is_critical = true,
                s.centrality = $centrality,
                s.in_degree = $in_degree,
                s.critical_reason = $reason
        """, {
            "name": name,
            "centrality": svc.get("centrality", 0),
            "in_degree": svc.get("in_degree", 0),
            "reason": svc.get("reason", ""),
        })


def _save_timeline(timeline: list[dict], fingerprint: str, service: str) -> None:
    """Save key timeline events linked to the incident."""
    # Only save high/critical events to avoid noise
    important = [e for e in timeline if e.get("severity") in ("high", "critical")]

    for ev in important[:15]:
        _run("""
            MATCH (i:Incident {fingerprint: $fingerprint})
            CREATE (t:TraceEvent {
                timestamp: $timestamp,
                event: $event,
                source: $source,
                severity: $severity,
                service: $service
            })
            MERGE (t)-[:PART_OF_TRACE]->(i)
        """, {
            "fingerprint": fingerprint,
            "timestamp": ev.get("timestamp", ""),
            "event": str(ev.get("event", ""))[:200],
            "source": ev.get("source", ""),
            "severity": ev.get("severity", ""),
            "service": ev.get("service", service),
        })


def _save_recommendations(recommendations: list, fingerprint: str, service: str) -> None:
    """Save recommendations linked to the incident."""
    for rec in recommendations[:8]:
        action = rec.get("action", str(rec)) if isinstance(rec, dict) else str(rec)
        priority = rec.get("priority", "medium") if isinstance(rec, dict) else "medium"

        _run("""
            MATCH (i:Incident {fingerprint: $fingerprint})
            CREATE (r:Recommendation {
                action: $action,
                priority: $priority,
                service: $service
            })
            MERGE (r)-[:ADDRESSES]->(i)
        """, {
            "fingerprint": fingerprint,
            "action": str(action)[:300],
            "priority": priority,
            "service": service,
        })


# ============================================================
# Query Helpers
# ============================================================


def query_related_incidents(service: str, limit: int = 10) -> list[dict]:
    """Find past incidents affecting a service."""
    return _run("""
        MATCH (i:Incident)-[:AFFECTS]->(s:Service {name: $service})
        RETURN i.fingerprint as fingerprint,
               i.summary as summary,
               i.root_cause as root_cause,
               i.severity as severity,
               i.confidence as confidence,
               i.timestamp as timestamp
        ORDER BY i.timestamp DESC
        LIMIT $limit
    """, {"service": service, "limit": limit})


def query_service_dependencies(service: str) -> dict:
    """Get full dependency context for a service."""
    upstreams = _run("""
        MATCH (s:Service)-[:DEPENDS_ON]->(t:Service {name: $service})
        RETURN s.name as name, s.is_critical as is_critical
    """, {"service": service})

    downstreams = _run("""
        MATCH (s:Service {name: $service})-[:DEPENDS_ON]->(t:Service)
        RETURN t.name as name, t.is_critical as is_critical
    """, {"service": service})

    calls_to = _run("""
        MATCH (s:Service {name: $service})-[c:CALLS]->(t:Service)
        RETURN t.name as name, c.latency_ms as latency_ms,
               c.has_errors as has_errors, c.confidence as confidence
    """, {"service": service})

    return {
        "service": service,
        "upstreams": upstreams,
        "downstreams": downstreams,
        "calls_to": calls_to,
    }


def query_failure_propagation(service: str, depth: int = 4) -> list[dict]:
    """Find failure propagation paths from a service."""
    return _run("""
        MATCH path = (s:Service {name: $service})<-[:CAUSED_BY*1..4]-(t:Service)
        RETURN [n in nodes(path) | n.name] as chain,
               length(path) as depth
        ORDER BY depth DESC
        LIMIT 10
    """, {"service": service})


def query_blast_amplifiers(min_impacts: int = 2) -> list[dict]:
    """Find services that amplify blast radius."""
    return _run("""
        MATCH (s:Service)-[r:IMPACTS]->(t:Service)
        WITH s, count(t) as impact_count
        WHERE impact_count >= $min_impacts
        RETURN s.name as service,
               impact_count,
               s.is_critical as is_critical
        ORDER BY impact_count DESC
        LIMIT 10
    """, {"min_impacts": min_impacts})


def query_high_risk_services() -> list[dict]:
    """Find services with high risk based on graph topology."""
    return _run("""
        MATCH (s:Service)
        OPTIONAL MATCH (s)<-[:DEPENDS_ON]-(upstream:Service)
        OPTIONAL MATCH (s)-[:DEPENDS_ON]->(downstream:Service)
        OPTIONAL MATCH (i:Incident)-[:AFFECTS]->(s)
        WITH s,
             count(DISTINCT upstream) as in_degree,
             count(DISTINCT downstream) as out_degree,
             count(DISTINCT i) as incident_count
        WHERE in_degree >= 2 OR incident_count >= 2
        RETURN s.name as service,
               in_degree,
               out_degree,
               incident_count,
               s.is_critical as is_critical
        ORDER BY incident_count DESC, in_degree DESC
        LIMIT 15
    """)


def load_incident_context(service: str) -> dict:
    """Load full incident context for a service from Neo4j.

    Used to enrich investigations with historical graph knowledge.
    """
    return {
        "dependencies": query_service_dependencies(service),
        "past_incidents": query_related_incidents(service, limit=5),
        "failure_chains": query_failure_propagation(service),
        "risk_profile": query_high_risk_services(),
    }
