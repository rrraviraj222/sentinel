"""
Save Incident Memory Node
==========================
Runs after: historical_learning
Runs before: END

Builds an IncidentMemory record from the completed investigation state
and persists it to artifacts/incident_memory/incidents.jsonl.

Skips saving if:
  - No service name resolved
  - No root cause or signals found
  - Incident ID already exists in store (idempotent)

State reads:
    All investigation state fields (via IncidentMemory.from_rca_state)

State writes:
    saved_incident_memory: dict   — the saved record (for audit/debug)
"""
import uuid

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.incident_memory.incident_schema import IncidentMemory
from src.intelligence.incident_memory.memory_store import save, exists

logger = get_logger()


def _finalize_investigation_trace(state: IncidentState) -> None:
    """Write the human-readable investigation trace file at end of pipeline."""
    try:
        from src.observability.investigation_trace import get_trace
        from src.observability.trace_hooks import trace_final_result
        trace = get_trace(state)
        # Add final result section
        total_time = 0.0
        try:
            from datetime import datetime, timezone
            started = state.get("investigation_started_at", "")
            if started:
                start_dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
                total_time = (datetime.now(timezone.utc) - start_dt).total_seconds()
        except Exception:
            pass
        trace_final_result(state, total_time_s=total_time)
        trace.finalize(state)
    except Exception as e:
        logger.debug(f"[save_incident_memory] trace finalize failed: {e}")


@safe_node("save_incident_memory", fallback={"saved_incident_memory": {}})
def save_incident_memory_node(state: IncidentState) -> dict:
    parsed  = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or parsed.get("service_name")
        or ""
    )

    if not service:
        logger.info("[save_incident_memory] no service — skipping")
        _finalize_investigation_trace(state)
        return {"saved_incident_memory": {}}

    # Use existing investigation_id or generate one
    incident_id = (
        state.get("investigation_id")
        or state.get("incident_fingerprint")
        or f"INC-{uuid.uuid4().hex[:8].upper()}"
    )

    # Skip if already saved (idempotent)
    if exists(incident_id):
        logger.info(f"[save_incident_memory] {incident_id} already saved — skipping")
        _finalize_investigation_trace(state)
        return {"saved_incident_memory": {"incident_id": incident_id, "skipped": True}}

    record = IncidentMemory.from_rca_state(incident_id, dict(state))

    # Skip if no meaningful content
    if not record.root_cause and not record.signals and not record.t0_signal:
        logger.info(f"[save_incident_memory] {incident_id} has no content — skipping")
        _finalize_investigation_trace(state)
        return {"saved_incident_memory": {}}

    save(record)
    logger.info(
        f"[save_incident_memory] saved {incident_id} "
        f"service={record.service} root={record.root_service} "
        f"signals={record.signals}"
    )

    _finalize_investigation_trace(state)

    return {"saved_incident_memory": record.to_dict()}
