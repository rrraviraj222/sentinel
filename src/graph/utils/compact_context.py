import json
from src.state.incident_state import IncidentState


def compact_context(state: IncidentState) -> str:
    return json.dumps({
        "raw_input": state.get("raw_input", ""),
        "parsed_input": state.get("parsed_input", {}),
        "t0_context": state.get("t0_context", {}),
        "timeline": state.get("timeline", []),
        "gcp_findings": state.get("gcp_findings", {}),
        "k8s_findings": state.get("k8s_findings", {}),
        "code_findings": state.get("code_findings", {}),
        "knowledge_findings": state.get("knowledge_findings", {}),
        "ranked_evidence": state.get("ranked_evidence", []),
        "retry_node": state.get("retry_node"),
    }, default=str)
