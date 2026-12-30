from src.state.incident_state import IncidentState


def validate_rca_node(state: IncidentState) -> dict:
    rca = state.get("rca_report") or {}
    evidence = rca.get("supporting_evidence") or []

    valid_ids = {
        e.get("id")
        for e in evidence
        if isinstance(e, dict) and e.get("id")
    }

    invalid = []
    recommendations = rca.get("recommendations", [])

    for i, rec in enumerate(recommendations):
        ids = rec.get("evidence_ids") or []

        if not ids:
            invalid.append({
                "index": i,
                "reason": "recommendation has no evidence_ids",
                "recommendation": rec,
            })
            continue

        missing = [eid for eid in ids if eid not in valid_ids]
        if missing:
            invalid.append({
                "index": i,
                "reason": f"unknown evidence_ids: {missing}",
                "recommendation": rec,
            })

    return {
        "rca_validation": {
            "valid": len(invalid) == 0,
            "invalid_recommendations": invalid,
            "valid_evidence_ids": list(valid_ids),
        }
    }
