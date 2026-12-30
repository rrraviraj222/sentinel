from typing import Literal
from src.state.incident_state import IncidentState

BudgetRoute = Literal[
    "retry_gcp",
    "retry_k8s",
    "retry_code",
    "retry_knowledge",
    "finalize",
]


def budget_router(state: IncidentState) -> BudgetRoute:
    try:
        budget = state.get("investigation_budget", {})

        if budget.get("exhausted"):
            return "finalize"

        retry_node = state.get("retry_node", "gcp")

        if retry_node == "gcp":
            return "retry_gcp"
        if retry_node == "k8s":
            return "retry_k8s"
        if retry_node == "code":
            return "retry_code"

        return "retry_knowledge"
    except OSError:
        return "finalize"
