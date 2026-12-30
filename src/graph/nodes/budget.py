"""
Budget Node
============
Called by the RCA grader when it needs more evidence.
Increments graph_rounds and checks all hard limits.

Uses canonical constants from src/graph/budget.py.
"""
from src.state.incident_state import IncidentState
from src.graph.budget import (
    MAX_GRAPH_ROUNDS,
    is_exhausted,
    increment_agent_calls,
    build_exhausted_budget,
)


def budget_node(state: IncidentState) -> dict:

    budget = dict(state.get("investigation_budget") or {})

    # Increment round counter
    budget = increment_agent_calls(budget, agent="retry")

    exhausted, reason = is_exhausted(budget)
    if exhausted:
        budget = build_exhausted_budget(reason, budget)

    return {
        "investigation_rounds": budget["graph_rounds"],
        "investigation_budget": budget,
    }
