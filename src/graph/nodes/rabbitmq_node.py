"""RabbitMQ domain node in investigation graph.

Credential resolution follows the existing pattern (same as src/integrations/rabbitmq/client.py):
1. Try service-specific credentials via resolver (Kubernetes secret, vault, etc.)
2. Fall back to environment variables (RABBITMQ_HOST, RABBITMQ_USER, etc.)
"""

from src.state.incident_state import IncidentState
from src.agents.rabbitmq import synthesize_rabbitmq_finding
from src.common.logger import get_logger

logger = get_logger()


def _get_broker_connection(service: str, namespace: str) -> dict | None:
    """Get RabbitMQ broker connection for service.
    
    Uses existing credential resolver pattern:
    1. discover_broker_for_service() - K8s secrets, vault, etc.
    2. _conn_from_env() - Environment variables fallback
    """
    from src.integrations.rabbitmq.client import (
        discover_broker_for_service, _conn_from_env
    )
    
    # Try service-specific discovery first (same as existing RabbitMQ client)
    conn = discover_broker_for_service(service, namespace)
    if conn and conn.get("host"):
        return conn
    
    # Fall back to env vars (RABBITMQ_HOST, RABBITMQ_USER, RABBITMQ_PASSWORD, etc.)
    return _conn_from_env()


def _check_service_uses_rabbitmq(service: str, service_profile: dict | None) -> bool:
    """Check if service is known to use RabbitMQ.
    
    Returns True only if:
    - Service name contains word boundary match for: worker/consumer/queue/async/job/task/processor
    - Service profile role contains: worker/consumer/processor/async
    """
    import re
    
    if not service:
        return False
    
    service_lower = service.lower()
    
    # Check service name patterns with word boundaries (prevents "api-process-logs" false positive)
    rabbitmq_patterns = r"\b(worker|consumer|queue|async|job|task|processor)\b"
    if re.search(rabbitmq_patterns, service_lower):
        return True
    
    # Check service profile role
    if service_profile:
        role = (service_profile.get("role") or "").lower()
        if any(p in role for p in ["worker", "consumer", "processor", "async"]):
            return True
    
    return False


def _check_rabbitmq_configured(service: str, namespace: str) -> tuple[bool, str]:
    """Verify RabbitMQ broker is reachable using credential resolver.
    
    Returns (is_configured, reason_if_not)
    """
    from src.integrations.rabbitmq.client import is_available
    
    try:
        conn = _get_broker_connection(service, namespace)
        if not conn or not conn.get("host"):
            return False, "No broker connection available (env vars or K8s secret not found)"
        
        # Try to reach management API
        if is_available(conn):
            return True, ""
        return False, "RabbitMQ broker not reachable at " + conn.get("host", "unknown")
    except Exception as e:
        return False, f"Connection check failed: {str(e)[:50]}"


def rabbitmq_node(state: IncidentState) -> dict:
    """Run RabbitMQ analysis for the active service.
    
    Smart checks (in order):
    1. Not already analyzed in this investigation (deduplication)
    2. Service uses RabbitMQ? (skip if API/gateway service, etc.)
    3. Credentials configured? (skip if not accessible)
    4. Broker reachable? (graceful fail if not)
    
    NOTE: Incident age check moved to investigation planner.
    Only node reaches here if age < 15 min (planner filters old incidents).
    
    Returns structured agent finding with signal_type, severity, failure_role.
    """
    from src.core.execution_events import emit_event
    from src.intelligence.rabbitmq.analyzer import analyze_rabbitmq_for_incident
    
    service = state.get("active_service") or ""
    service_profile = state.get("service_profile") or {}
    namespace = state.get("active_namespace") or "production"
    time_window = state.get("active_time_range") or {}
    
    if not service:
        logger.warning("[rabbitmq] No active service - skipping")
        return {"rabbitmq_findings": None}
    
    # Check 1: Already analyzed? (avoid retry duplication)
    if state.get("rabbitmq_findings") and state.get("rabbitmq_findings") is not None:
        logger.info("[rabbitmq] Already analyzed in this investigation - skipping retry")
        return {"rabbitmq_findings": state.get("rabbitmq_findings")}
    
    # Check 2: Does this service use RabbitMQ?
    if not _check_service_uses_rabbitmq(service, service_profile):
        logger.info(f"[rabbitmq] Service {service} doesn't appear to use RabbitMQ - skipping")
        return {"rabbitmq_findings": None}
    
    # Check 3: Is RabbitMQ configured and reachable?
    is_configured, config_reason = _check_rabbitmq_configured(service, namespace)
    if not is_configured:
        logger.warning(f"[rabbitmq] Not configured: {config_reason}")
        return {"rabbitmq_findings": None}
    
    # Check 4: Query broker (graceful fail if unreachable)
    try:
        import time
        start_ms = time.perf_counter() * 1000
        emit_event("rabbitmq", "running", reason=f"Analyzing broker health for {service}")
        
        start_time_str = time_window.get("start") or ""
        findings = analyze_rabbitmq_for_incident(
            service_name=service,
            incident_time=start_time_str,
            namespace=namespace,
        )
        
        duration_ms = time.perf_counter() * 1000 - start_ms
        
        if not findings:
            logger.info(f"[rabbitmq] No broker health issues found for {service}")
            emit_event("rabbitmq", "completed", duration_ms=duration_ms, summary="No issues found")
            return {"rabbitmq_findings": None}
        
        task = f"Analyze RabbitMQ health for {service} during incident starting at {start_time_str}"
        context = f"Service: {service}, Namespace: {namespace}, Incident window: {time_window}"
        tool_evidence = str(findings)
        
        finding = synthesize_rabbitmq_finding(task, context, tool_evidence)
        logger.info(
            f"[rabbitmq] {service}: {len(findings)} findings, "
            f"severity={finding.severity}, role={finding.failure_role}"
        )
        
        emit_event(
            "rabbitmq",
            "completed",
            duration_ms=duration_ms,
            summary=f"Found {len(findings)} broker issues"
        )
        
        return {
            "rabbitmq_findings": finding.model_dump(),
            "target_domain": "rabbitmq",
        }
    
    except Exception as e:
        logger.error(f"[rabbitmq] Analysis failed: {e}")
        emit_event("rabbitmq", "failed", reason=str(e)[:100])
        return {"rabbitmq_findings": None}
