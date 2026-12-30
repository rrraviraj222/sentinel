"""
Budget Check Node
==================
Runs after dependency_pivot, before evidence_fusion.

Checks all early-stop conditions:
- Budget exhausted (hard limit)
- T0 confidence high
- Dependency pivot confidence high
- 2+ agents agree on root service
- Enough root-cause evidence collected

Writes:
- investigation_budget  (updated with stop_reason if stopping)
- budget_stop_early     (bool — read by early_stop_router)
- budget_stop_reason    (str — included in final RCA if stopping)
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.graph.budget import (
    should_stop_early,
    increment_agent_calls,
    build_exhausted_budget,
    MAX_AGENT_CALLS,
    MAX_GRAPH_ROUNDS,
)

logger = get_logger()


@safe_node("budget_check", fallback={"budget_stop_early": False, "budget_stop_reason": ""})
def budget_check_node(state: IncidentState) -> dict:
    budget = dict(state.get("investigation_budget") or {})

    # Increment graph_rounds for this check pass
    budget = increment_agent_calls(budget, agent="check")

    t0_candidate = state.get("t0_candidate") or {}
    pivot_result = state.get("dependency_pivot_result") or {}
    ranked_evidence = state.get("ranked_evidence") or []
    agent_findings = [
        f for f in [
            state.get("k8s_findings"),
            state.get("gcp_findings"),
            state.get("code_findings"),
            state.get("knowledge_findings"),
        ]
        if f and isinstance(f, dict)
    ]

    stop, reason = should_stop_early(
        budget=budget,
        t0_candidate=t0_candidate,
        dependency_pivot_result=pivot_result,
        ranked_evidence=ranked_evidence,
        agent_findings=agent_findings,
    )

    if stop:
        budget = build_exhausted_budget(reason, budget)
        logger.info(f"[budget_check] STOP_EARLY reason={reason}")
    else:
        logger.info(
            f"[budget_check] continue "
            f"rounds={budget.get('graph_rounds')} "
            f"agents={budget.get('agent_calls')} "
            f"evidence={len(ranked_evidence)}"
        )

    return {
        "investigation_budget": budget,
        "investigation_rounds":  budget.get("graph_rounds", 0),
        "budget_stop_early":     stop,
        "budget_stop_reason":    reason if stop else "",
    }
