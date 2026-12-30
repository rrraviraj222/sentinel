"""
Predictive Analysis Node
==========================
Predicts future failures and analyzes deployment risk.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.graph.intelligence.deployment_risk import analyze_deployment_risk
from src.prediction.predict_incidents import predict_next_failures
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("predictive_analysis", fallback={"predicted_failures": [], "deployment_risk": {}})
def predictive_analysis_node(state: IncidentState) -> dict:
    # Predict future failures
    predictions = predict_next_failures()

    # Analyze deployment risk
    parsed = state.get("parsed_input", {}) or {}
    service = parsed.get("service_name", "unknown")
    incident_time = parsed.get("incident_time", "")

    deployment_risk = analyze_deployment_risk(
        code_findings=state.get("code_findings", {}),
        deployment_timestamp="",  # Extracted from MR data inside the function
        incident_timestamp=incident_time,
        historical_matches=state.get("historical_matches", []),
        runtime_dep_graph=state.get("runtime_dependency_graph", {}),
        trace_edges=state.get("runtime_trace_edges", []),
        critical_services=state.get("critical_services", []),
        blast_radius=state.get("blast_radius", {}),
        service=service,
    )

    logger.info(
        f"Predictive: {len(predictions)} failure predictions, "
        f"deploy_risk={deployment_risk.get('risk_level', 'none')}"
    )

    return {
        "predicted_failures": predictions,
        "deployment_risk": deployment_risk,
    }
