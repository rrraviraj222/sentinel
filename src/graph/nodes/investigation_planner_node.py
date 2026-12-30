"""
Investigation Planner Node
===========================
Runs after service_profile, before resolve_components.

Calls investigation_planner.plan() to decide agent order and priority.
Writes investigation_plan to state for downstream nodes to read.

The planner does NOT execute tools — it only decides the investigation order.
Agents execute the actual tool calls.
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.agents.planner.investigation_planner import plan
from src.core.node_events import node_started, node_completed
from src.core.event_stream import Stage

logger = get_logger()


@safe_node("investigation_planner", fallback={"investigation_plan": {}})
def investigation_planner_node(state: IncidentState) -> dict:
    run_id = state.get("run_id") or ""
    node_started(run_id, Stage.PLAN_BUILT, "Building investigation plan")
    parsed = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or parsed.get("service_name")
        or ""
    )

    service_profile = (
        (state.get("service_profiles") or {}).get(service)
        or state.get("service_criticality_profile")
        or {}
    )

    result = plan(
        user_query=state.get("raw_input") or "",
        parsed_input=parsed,
        service_profile=service_profile,
        time_window=state.get("time_window") or {},
        intent=state.get("investigation_mode") or "FULL_INCIDENT",
        dependency_map=(state.get("dependency_map") or
                        _load_dep_map()),
        budget_status=state.get("investigation_budget") or {},
    )

    logger.info(
        f"[investigation_planner] service={service} "
        f"query_type={result.get('query_type')} "
        f"steps={[s['agent'] for s in result.get('steps', [])]} "
        f"confidence={result.get('planner_confidence')}"
    )

    steps = [s["agent"] for s in result.get("steps", [])]
    node_completed(
        run_id, Stage.PLAN_BUILT,
        f"Plan: {result.get('query_type')} query, agents: {', '.join(steps)}",
        metadata={"query_type": result.get("query_type") or "",
                  "agent_order": steps,
                  "confidence": result.get("planner_confidence") or ""},
    )

    return {"investigation_plan": result}


def _load_dep_map() -> dict:
    """Load dependency map from disk. Returns empty map on failure."""
    try:
        from src.integrations.knowledge_graph.dependency_core import load_dependency_map
        return load_dependency_map()
    except Exception:
        return {"edges": []}
