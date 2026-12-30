"""
State Adapter
=============
Central compatibility layer between OLD state keys
and NEW runtime pipeline keys.

WHY:
Backend pipeline was migrated to new structured state keys
but UI still reads old keys.

This adapter prevents UI breakage during refactors.
"""

from typing import Any


def get_timeline(state: dict) -> list:
    return (
        state.get("timeline_events")
        or state.get("incident_timeline")
        or state.get("timeline")
        or []
    )


def get_trace_data(state: dict) -> list:
    return (
        state.get("trace_data")
        or state.get("trace_findings")
        or []
    )


def get_dependency_graph(state: dict) -> Any:
    result = (
        state.get("runtime_graph")
        or state.get("runtime_dependency_graph")
        or {}
    )
    # runtime_graph must be a dict — if it's a list (dependency_chain), skip it
    if not isinstance(result, dict):
        result = {}
    return result


def get_dependency_chain(state: dict) -> list:
    result = state.get("dependency_chain") or []
    if not isinstance(result, list):
        return []
    return result


def get_impacts(state: dict) -> dict:
    blast = state.get("blast_radius") or {}
    direct = blast.get("direct_impacts") or []
    indirect = blast.get("indirect_impacts") or []

    if not direct and not indirect:
        legacy = (
            blast.get("impacted_services")
            or blast.get("affected_services")
            or blast.get("services")
            or []
        )
        return {"direct": legacy, "indirect": [], "all_impacted": legacy}

    return {
        "direct": direct,
        "indirect": indirect,
        "all_impacted": direct + indirect,
    }


def get_structured_metrics(state: dict) -> dict:
    return (
        state.get("structured_metrics")
        or state.get("metrics")
        or {}
    )


def get_customer_impact(state: dict) -> dict:
    return (
        state.get("customer_impact")
        or state.get("impact_summary")
        or {}
    )


def get_root_cause(state: dict) -> dict:
    return (
        state.get("root_cause")
        or state.get("suspected_root_cause")
        or {}
    )


def get_evidence(state: dict) -> list:
    return (
        state.get("ranked_evidence")
        or state.get("evidence_items")
        or state.get("evidence")
        or []
    )


def get_confidence(state: dict) -> str:
    return (
        state.get("confidence")
        or state.get("overall_confidence")
        or "low"
    )


def get_escalation(state: dict) -> dict:
    return (
        state.get("escalation")
        or state.get("investigation_recommendation")
        or {}
    )


def get_severity(state: dict) -> str:
    return (
        state.get("severity")
        or state.get("severity_level")
        or "unknown"
    )


def get_blast_radius(state: dict) -> dict:
    return state.get("blast_radius") or {}


def get_root_service(state: dict) -> str:
    rca = state.get("rca_report") or {}
    root_conf = state.get("root_cause_confidence") or {}
    return (
        root_conf.get("service")
        or rca.get("root_cause_service")
        or state.get("active_service")
        or ""
    )
