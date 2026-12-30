from src.tools.knowledg.dependecy_map import get_service_dependency_map
from src.tools.knowledg.topology import (
    format_blast_radius,
    format_causal_chain_analysis,
    format_mitigation_recommendations,
    format_similar_incidents,
)


def _tool_call(tool, payload: dict | None = None):
    payload = payload or {}

    if hasattr(tool, "invoke"):
        return tool.invoke(payload)

    return tool(**payload)


def _filter_dependency_map(full_map: str, service: str) -> str:
    """Keep only lines mentioning the incident service to avoid context bloat."""
    if not full_map or not service or service == "unknown":
        return full_map or ""

    service_lower = service.lower()
    lines = full_map.splitlines()
    filtered = [
        line for line in lines
        if service_lower in line.lower() or line.startswith("#") or line.startswith("=")
    ]

    if not filtered:
        return f"No dependency edges found involving {service}"

    return "\n".join(filtered)


def collect_knowledge_evidence(
    service: str,
    incident_services: list[str],
    symptoms: list[str],
    errors: list,
) -> dict:
    """Call knowledge graph tools, return results dict."""

    results = {
        "service_dependency_map": None,
        "service_blast_radius": None,
        "causal_chain_analysis": None,
        "similar_incidents": None,
        "historical_mitigations": None,
    }

    try:
        full_map = _tool_call(get_service_dependency_map, {})
        results["service_dependency_map"] = _filter_dependency_map(full_map, service)
    except Exception as e:
        errors.append(f"get_service_dependency_map failed: {e}")

    try:
        results["service_blast_radius"] = format_blast_radius(
            service_name=service, max_depth=4,
        )
    except Exception as e:
        errors.append(f"format_blast_radius failed: {e}")

    try:
        results["causal_chain_analysis"] = format_causal_chain_analysis(
            incident_services=incident_services,
        )
    except Exception as e:
        errors.append(f"format_causal_chain_analysis failed: {e}")

    try:
        results["similar_incidents"] = format_similar_incidents(
            incident_services=incident_services, symptoms=symptoms,
        )
    except Exception as e:
        errors.append(f"format_similar_incidents failed: {e}")

    try:
        results["historical_mitigations"] = format_mitigation_recommendations(
            impacted_services=incident_services, symptoms=symptoms,
        )
    except Exception as e:
        errors.append(f"format_mitigation_recommendations failed: {e}")

    return results
