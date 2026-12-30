"""
Final RCA Node
===============
Generates enterprise-grade RCA report using the report builder,
persists to storage, and adds to vector memory.
"""

from datetime import datetime, timezone

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.reporting.rca_report_builder import build_rca_report
from src.state.incident_state import IncidentState
from src.storage.rca_store import save_rca
from src.storage.fingerprint import build_incident_fingerprint
from src.storage.vector_memory import add_incident_to_memory
from src.graph.utils.safe_merge import safe_node_output

logger = get_logger()


@safe_node("final_rca", fallback={"final_markdown": "# RCA Generation Failed\n\nUnable to generate report."})
def final_rca_node(state: IncidentState) -> dict:
    # Generate enterprise report
    report = build_rca_report(state)
    markdown = report["markdown"]
    json_report = report["json_report"]

    # Apply coverage-based confidence adjustment
    try:
        from src.graph.intelligence.evidence_coverage import (
            apply_coverage_to_confidence,
            build_coverage_gap_message,
        )
        coverage = state.get("evidence_coverage") or {}
        if coverage:
            original_conf = state.get("weighted_confidence_score", 0.0) or 0.0
            adjusted_conf, gap_explanation = apply_coverage_to_confidence(original_conf, coverage)
            if adjusted_conf != original_conf:
                gap_msg = build_coverage_gap_message(coverage)
                if gap_msg:
                    markdown = markdown + f"\n\n{gap_msg}"
                logger.info(
                    f"[final_rca] coverage_adjusted_confidence "
                    f"original={original_conf:.3f} adjusted={adjusted_conf:.3f}"
                )
    except Exception as e:
        logger.warning(f"[final_rca] coverage adjustment failed: {e}")

    raw_gcp_evidence = state.get("raw_gcp_evidence") or {}
    metrics_validation = raw_gcp_evidence.get("metrics_window_validation") or {}
    if metrics_validation.get("status") == "insufficient_data":
        warning_msg = f"\n\n⚠️ **WARNING: Insufficient Metrics Data**\n\n{metrics_validation.get('warning')}\n\nThe RCA may correlate stale events. Verify independently."
        markdown = markdown + warning_msg
        logger.warning(f"[final_rca] VALIDATION: {metrics_validation.get('warning')}")

    # Extract key fields
    final_answer = state.get("final_answer", {}) or {}
    severity = json_report.get("metadata", {}).get("severity", "unknown")
    needs_escalation = json_report.get("metadata", {}).get("needs_escalation", False)

    # Build persistence payload
    incident_id = (
        state.get("investigation_id")
        or state.get("incident_id")
        or state.get("namespace")
        or "unknown_incident"
    )

    payload = {
        "incident_id": incident_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "service": json_report.get("metadata", {}).get("service", "unknown"),
        "namespace": json_report.get("metadata", {}).get("namespace", "unknown"),
        "severity": severity,
        "needs_escalation": needs_escalation,
        "root_cause": json_report.get("root_cause", {}),
        "timeline": json_report.get("timeline", {}),
        "dependencies": json_report.get("dependencies", {}),
        "blast_radius": json_report.get("blast_radius", {}),
        "quality": json_report.get("quality", {}),
        "recommendations": json_report.get("recommendations", []),
        "predicted_risks": json_report.get("predicted_risks", []),
        "parsed_input": state.get("parsed_input"),
    }

    # Fingerprint
    fingerprint = build_incident_fingerprint(payload)
    payload["incident_fingerprint"] = fingerprint

    # Persist
    saved_path = save_rca(incident_id=incident_id, payload=payload)
    logger.info(f"RCA saved: {saved_path} [{fingerprint}]")

    # Vector memory
    add_incident_to_memory(payload)

    # Append budget exhausted message if investigation was stopped early
    stop_reason = state.get("budget_stop_reason") or ""
    if stop_reason:
        from src.graph.budget import exhausted_message
        markdown = markdown + exhausted_message(stop_reason)
        logger.info(f"[final_rca] budget_stop appended: {stop_reason}")

    # P0.6: Use safe_node_output to never overwrite populated fields
    raw_output = {
        "final_markdown": markdown,
        "final_answer": final_answer,
        "severity": severity,
        "needs_escalation": needs_escalation,
        "incident_fingerprint": fingerprint,
        "metrics": state.get("metrics") or {},
        "trace_data": state.get("trace_data") or [],
        "dependency_chain": state.get("dependency_chain") or [],
        "runtime_graph": state.get("runtime_graph") or {},
        "blast_radius": state.get("blast_radius") or {},
        "failure_chain": state.get("failure_chain") or {},
        "timeline_events": (
            state.get("timeline_events")
            or state.get("incident_timeline")
            or state.get("timeline")
            or []
        ),
    }
    return safe_node_output(state, raw_output)
