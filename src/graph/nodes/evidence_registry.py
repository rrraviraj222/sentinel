from src.state.incident_state import IncidentState


def evidence_registry_node(state: IncidentState) -> dict:
    """
    Central registry for all validated evidence.

    Responsibilities:
    - ensure every evidence item has stable ID
    - build evidence lookup registry
    - keep evidence normalized
    - prepare evidence for RCA + recommendations
    """

    evidence = (
        state.get("causal_evidence")
        or state.get("normalized_evidence")
        or []
    )

    registry = {}
    clean_list = []
    evidence_by_service = {}
    evidence_timeline = []

    counter = 1

    for item in evidence:
        if not isinstance(item, dict):
            continue

        # Assign stable evidence ID
        ev_id = item.get("id")

        if not ev_id:
            ev_id = f"E{counter}"
            counter += 1

        item["id"] = ev_id

        # Registry
        registry[ev_id] = item

        # Clean list
        clean_list.append(item)

        # Group by service
        service = item.get("service", "unknown")

        if service not in evidence_by_service:
            evidence_by_service[service] = []

        evidence_by_service[service].append(ev_id)

        # Timeline
        timestamp = item.get("timestamp")

        if timestamp:
            evidence_timeline.append({
                "id": ev_id,
                "timestamp": timestamp,
                "signal": item.get("signal"),
                "source": item.get("source"),
            })

    # Sort timeline
    evidence_timeline = sorted(
        evidence_timeline,
        key=lambda x: x.get("timestamp") or ""
    )

    return {
        "evidence_registry": registry,
        "causal_evidence": clean_list,
        "evidence_by_service": evidence_by_service,
        "evidence_timeline": evidence_timeline,
    }
