from src.state.incident_state import IncidentState

EXPECTED_FINDINGS = [
    "gcp_findings",
    "k8s_findings",
    "code_findings",
]

def investigation_barrier_node(state: IncidentState) -> dict:
    complted =[]

    for key in EXPECTED_FINDINGS:
        if state.get(key):
            complted.append(key)
    return{
        "completed_investigations":complted,
        }
