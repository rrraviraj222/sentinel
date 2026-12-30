"""
Replan Node
============
Runs after normalize_evidence, before detect_t0.

Calls replanner.replan() with current evidence and plan state.
Writes replan_result to state.

Downstream nodes read replan_result to:
  - stop_now → skip to escalation_decision
  - steps_to_skip → agents skip their work
  - new_steps → appended to investigation_plan.steps
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.agents.planner.replanner import replan

logger = get_logger()


@safe_node("replan", fallback={"replan_result": {"should_replan": False, "reason": "node error", "new_steps": [], "steps_to_skip": [], "stop_now": False}})
def replan_node(state: IncidentState) -> dict:
    original_plan = state.get("investigation_plan") or {}
    completed_steps = state.get("agent_called") or []

    # Collect all agent findings into a flat list
    agent_findings = _collect_agent_findings(state)

    result = replan(
        original_plan=original_plan,
        completed_steps=completed_steps,
        agent_findings=agent_findings,
        ranked_evidence=state.get("ranked_evidence") or [],
        t0_candidate=state.get("t0_context") or {},  # t0_candidate not yet set; use pre-investigation anchor
        budget_status=state.get("investigation_budget") or {},
        dependency_pivot_result=state.get("dependency_pivot_result") or {},
    )

    logger.info(
        f"[replan] should_replan={result['should_replan']} "
        f"stop_now={result['stop_now']} "
        f"reason={result['reason']!r} "
        f"new_steps={[s['agent'] for s in result['new_steps']]} "
        f"skip={result['steps_to_skip']}"
    )

    # Merge new_steps into investigation_plan if any
    updated_plan = _merge_new_steps(original_plan, result.get("new_steps", []))

    return {
        "replan_result": result,
        "investigation_plan": updated_plan,
    }


def _collect_agent_findings(state: IncidentState) -> list[dict]:
    """Flatten all agent findings into a single list with agent tag."""
    findings: list[dict] = []
    for agent, key in (
        ("gcp",       "gcp_findings"),
        ("k8s",       "k8s_findings"),
        ("code",      "code_findings"),
        ("knowledge", "knowledge_findings"),
    ):
        raw = state.get(key) or {}
        if raw:
            findings.append({**raw, "agent": agent})
    return findings


def _merge_new_steps(plan: dict, new_steps: list[dict]) -> dict:
    """Append new_steps to plan.steps, avoiding duplicate agents."""
    if not new_steps or not plan:
        return plan
    existing_agents = {s.get("agent") for s in plan.get("steps", [])}
    to_add = [s for s in new_steps if s.get("agent") not in existing_agents]
    if not to_add:
        return plan
    updated = dict(plan)
    updated["steps"] = list(plan.get("steps", [])) + to_add
    return updated
