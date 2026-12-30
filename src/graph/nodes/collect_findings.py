from src.state.incident_state import IncidentState


def _normalize_source_items(item):
    """
    Supports:
    - dict
    - list[dict]
    - None
    """
    if not item:
        return []

    if isinstance(item, list):
        return [x for x in item if isinstance(x, dict)]

    if isinstance(item, dict):
        return [item]

    return []


def collect_findings_node(state: IncidentState) -> dict:

    findings = []

    for source_key, source_name in [
        ("gcp_findings", "gcp"),
        ("k8s_findings", "k8s"),
        ("code_findings", "code"),
        ("knowledge_findings", "knowledge"),
        ("rabbitmq_evidence", "rabbitmq"),
    ]:
        source_items = _normalize_source_items(
            state.get(source_key)
        )

        for item in source_items:
            findings.append({
                "source": source_name,
                **item,
            })

    # de-duplicate by source + issue + signal + suspected_root_cause
    seen = set()
    unique = []

    for f in findings:
        key = (
            f.get("source"),
            f.get("issue"),
            f.get("signal"),
            f.get("suspected_root_cause"),
        )

        if key in seen:
            continue

        seen.add(key)
        unique.append(f)

    return {
        "evidence_items": unique,
    }
