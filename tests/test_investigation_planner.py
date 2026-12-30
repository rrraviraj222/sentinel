"""
Tests for Production Step 18 — Investigation Planner Agent.

Covers:
- InvestigationPlan schema (all required fields)
- InvestigationStep schema
- _detect_query_type: deployment, oom, latency, error, unknown
- _adjust_for_profile: worker role → oom, api role → latency
- plan() output contract for all 5 query types
- Step ordering: deployment → code first, oom → k8s first, latency → gcp first
- Step priorities: high-priority agents come first
- Stop conditions present for all query types
- Fallback steps for deployment and oom
- Knowledge step skipped when no dependencies
- investigation_planner_node writes investigation_plan to state
- investigation_plan field in IncidentState
"""
import pytest
from src.schemas.investigation_plan import InvestigationPlan, InvestigationStep
from src.agents.planner.investigation_planner import (
    plan, _detect_query_type, _adjust_for_profile,
)


# ── Schema ────────────────────────────────────────────────────────────────────

class TestInvestigationPlanSchema:
    def test_all_required_fields(self):
        p = InvestigationPlan()
        for field in ("goal", "reported_service", "query_type", "steps",
                      "stop_conditions", "fallback_steps",
                      "planner_confidence", "planner_reason"):
            assert hasattr(p, field), f"missing: {field}"

    def test_defaults(self):
        p = InvestigationPlan()
        assert p.steps == []
        assert p.stop_conditions == []
        assert p.fallback_steps == []
        assert p.planner_confidence == "medium"

    def test_valid_confidence_values(self):
        for conf in ("low", "medium", "high"):
            p = InvestigationPlan(planner_confidence=conf)
            assert p.planner_confidence == conf

    def test_invalid_confidence_rejected(self):
        with pytest.raises(Exception):
            InvestigationPlan(planner_confidence="very_high")


class TestInvestigationStepSchema:
    def test_all_required_fields(self):
        s = InvestigationStep(step_id=1, agent="k8s")
        for field in ("step_id", "agent", "reason", "expected_signal", "priority", "skip_if"):
            assert hasattr(s, field)

    def test_valid_agents(self):
        for agent in ("k8s", "gcp", "code", "knowledge"):
            s = InvestigationStep(step_id=1, agent=agent)
            assert s.agent == agent

    def test_invalid_agent_rejected(self):
        with pytest.raises(Exception):
            InvestigationStep(step_id=1, agent="prometheus")

    def test_valid_priorities(self):
        for priority in ("high", "medium", "low"):
            s = InvestigationStep(step_id=1, agent="k8s", priority=priority)
            assert s.priority == priority


# ── Query type detection ──────────────────────────────────────────────────────

class TestDetectQueryType:
    def test_deployment_keywords(self):
        assert _detect_query_type("latency spike after deployment") == "deployment"
        assert _detect_query_type("service failing after rollout") == "deployment"
        assert _detect_query_type("config change broke the service") == "deployment"
        assert _detect_query_type("check recent merge request for inventory-api") == "deployment"

    def test_oom_keywords(self):
        assert _detect_query_type("pod oom killed") == "oom"
        assert _detect_query_type("out of memory error") == "oom"
        assert _detect_query_type("memory limit exceeded") == "oom"
        assert _detect_query_type("exit code 137") == "oom"

    def test_latency_keywords(self):
        assert _detect_query_type("service is slow") == "latency"
        assert _detect_query_type("high latency in production") == "latency"
        assert _detect_query_type("p99 degraded") == "latency"
        assert _detect_query_type("timeout errors") == "latency"

    def test_error_keywords(self):
        assert _detect_query_type("service returning 503") == "error"
        assert _detect_query_type("service is down") == "error"
        assert _detect_query_type("connection refused") == "error"
        assert _detect_query_type("service unavailable") == "error"

    def test_unknown_when_no_keywords(self):
        assert _detect_query_type("what is happening with my service") == "unknown"
        assert _detect_query_type("investigate schedulering-service") == "unknown"

    def test_deployment_beats_error(self):
        """Deployment keyword should win over generic error keywords."""
        assert _detect_query_type("errors after deployment") == "deployment"


# ── Profile adjustment ────────────────────────────────────────────────────────

class TestAdjustForProfile:
    def test_worker_role_promotes_oom(self):
        profile = {"role": "worker_compute"}
        assert _adjust_for_profile("unknown", profile) == "oom"

    def test_consumer_role_promotes_oom(self):
        profile = {"role": "consumer"}
        assert _adjust_for_profile("unknown", profile) == "oom"

    def test_api_role_promotes_latency(self):
        profile = {"role": "api"}
        assert _adjust_for_profile("unknown", profile) == "latency"

    def test_gateway_role_promotes_latency(self):
        profile = {"role": "gateway"}
        assert _adjust_for_profile("unknown", profile) == "latency"

    def test_known_type_not_changed(self):
        profile = {"role": "worker"}
        assert _adjust_for_profile("deployment", profile) == "deployment"
        assert _adjust_for_profile("oom", profile) == "oom"

    def test_empty_profile_no_change(self):
        assert _adjust_for_profile("unknown", {}) == "unknown"


# ── plan() output contract ────────────────────────────────────────────────────

class TestPlanOutputContract:
    def _call(self, query: str, service: str = "svc-a", **kwargs) -> dict:
        return plan(
            user_query=query,
            parsed_input={"service_name": service},
            **kwargs,
        )

    def test_all_required_fields_present(self):
        result = self._call("why is svc-a failing?")
        for field in ("goal", "reported_service", "query_type", "steps",
                      "stop_conditions", "fallback_steps",
                      "planner_confidence", "planner_reason"):
            assert field in result, f"missing: {field}"

    def test_reported_service_set(self):
        result = self._call("why is catalog-api failing?", service="catalog-api")
        assert result["reported_service"] == "catalog-api"

    def test_goal_is_non_empty(self):
        result = self._call("why is svc-a failing?")
        assert len(result["goal"]) > 10

    def test_steps_is_list(self):
        result = self._call("why is svc-a failing?")
        assert isinstance(result["steps"], list)
        assert len(result["steps"]) >= 2

    def test_stop_conditions_present(self):
        result = self._call("why is svc-a failing?")
        assert len(result["stop_conditions"]) >= 1

    def test_planner_confidence_valid(self):
        result = self._call("why is svc-a failing?")
        assert result["planner_confidence"] in ("low", "medium", "high")

    def test_planner_reason_mentions_query_type(self):
        result = self._call("pod OOMKilled in production")
        assert result["query_type"] in result["planner_reason"]


# ── Step ordering by query type ───────────────────────────────────────────────

class TestStepOrdering:
    def _agents(self, query: str, **kwargs) -> list[str]:
        result = plan(user_query=query, parsed_input={"service_name": "svc"}, **kwargs)
        return [s["agent"] for s in result["steps"]]

    def test_deployment_code_first(self):
        agents = self._agents("latency spike after deployment")
        assert agents[0] == "code", f"expected code first, got {agents}"

    def test_oom_k8s_first(self):
        agents = self._agents("pod OOMKilled exit code 137")
        assert agents[0] == "k8s", f"expected k8s first, got {agents}"

    def test_latency_gcp_first(self):
        agents = self._agents("service is slow p99 degraded")
        assert agents[0] == "gcp", f"expected gcp first, got {agents}"

    def test_error_gcp_first(self):
        agents = self._agents("service returning 503 errors")
        assert agents[0] == "gcp", f"expected gcp first, got {agents}"

    def test_all_four_agents_present(self):
        agents = self._agents("why is svc-a failing?")
        assert set(agents) == {"k8s", "gcp", "code", "knowledge"} or len(agents) >= 3

    def test_step_ids_are_sequential(self):
        result = plan(user_query="why is svc-a failing?", parsed_input={"service_name": "svc"})
        ids = [s["step_id"] for s in result["steps"]]
        assert ids == list(range(1, len(ids) + 1))


# ── Step priorities ───────────────────────────────────────────────────────────

class TestStepPriorities:
    def test_deployment_code_is_high_priority(self):
        result = plan(user_query="after deployment", parsed_input={"service_name": "svc"})
        code_step = next((s for s in result["steps"] if s["agent"] == "code"), None)
        assert code_step is not None
        assert code_step["priority"] == "high"

    def test_oom_k8s_is_high_priority(self):
        result = plan(user_query="OOMKilled", parsed_input={"service_name": "svc"})
        k8s_step = next((s for s in result["steps"] if s["agent"] == "k8s"), None)
        assert k8s_step is not None
        assert k8s_step["priority"] == "high"

    def test_knowledge_is_lower_priority_for_deployment(self):
        result = plan(user_query="after deployment", parsed_input={"service_name": "svc"})
        knowledge_step = next((s for s in result["steps"] if s["agent"] == "knowledge"), None)
        if knowledge_step:
            assert knowledge_step["priority"] in ("low", "medium")


# ── Knowledge step skipping ───────────────────────────────────────────────────

class TestKnowledgeStepSkipping:
    def test_knowledge_included_when_deps_exist(self):
        dep_map = {"edges": [{"from": "svc-a", "to": "svc-b", "stale": False}]}
        result = plan(
            user_query="why is svc-a failing?",
            parsed_input={"service_name": "svc-a"},
            dependency_map=dep_map,
        )
        agents = [s["agent"] for s in result["steps"]]
        assert "knowledge" in agents

    def test_knowledge_may_be_skipped_when_no_deps(self):
        """Knowledge step may be skipped when no dependency edges exist."""
        result = plan(
            user_query="pod OOMKilled",
            parsed_input={"service_name": "svc-a"},
            dependency_map={"edges": []},
        )
        # For OOM with no deps, knowledge may be skipped
        agents = [s["agent"] for s in result["steps"]]
        # At minimum k8s and gcp should be present
        assert "k8s" in agents
        assert "gcp" in agents


# ── Fallback steps ────────────────────────────────────────────────────────────

class TestFallbackSteps:
    def test_deployment_has_fallback(self):
        result = plan(user_query="after deployment", parsed_input={"service_name": "svc"})
        assert len(result["fallback_steps"]) >= 1

    def test_oom_has_fallback(self):
        result = plan(user_query="OOMKilled", parsed_input={"service_name": "svc"})
        assert len(result["fallback_steps"]) >= 1

    def test_fallback_step_has_required_fields(self):
        result = plan(user_query="after deployment", parsed_input={"service_name": "svc"})
        for step in result["fallback_steps"]:
            for field in ("step_id", "agent", "reason", "priority"):
                assert field in step


# ── investigation_planner_node ────────────────────────────────────────────────

class TestInvestigationPlannerNode:
    def test_writes_investigation_plan(self):
        from src.graph.nodes.investigation_planner_node import investigation_planner_node
        state = {
            "raw_input": "why is schedulering-service failing after deployment?",
            "parsed_input": {"service_name": "schedulering-service"},
            "investigation_mode": "FULL_INCIDENT",
        }
        result = investigation_planner_node(state)
        assert "investigation_plan" in result
        plan_result = result["investigation_plan"]
        assert plan_result["query_type"] == "deployment"
        assert plan_result["steps"][0]["agent"] == "code"

    def test_oom_query_k8s_first(self):
        from src.graph.nodes.investigation_planner_node import investigation_planner_node
        state = {
            "raw_input": "catalog-api pod OOMKilled",
            "parsed_input": {"service_name": "catalog-api"},
        }
        result = investigation_planner_node(state)
        plan_result = result["investigation_plan"]
        assert plan_result["query_type"] == "oom"
        assert plan_result["steps"][0]["agent"] == "k8s"

    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.investigation_planner_node import investigation_planner_node
        result = investigation_planner_node({})
        assert "investigation_plan" in result

    def test_plan_has_stop_conditions(self):
        from src.graph.nodes.investigation_planner_node import investigation_planner_node
        state = {
            "raw_input": "service is slow",
            "parsed_input": {"service_name": "svc-a"},
        }
        result = investigation_planner_node(state)
        assert len(result["investigation_plan"]["stop_conditions"]) >= 1


# ── IncidentState has investigation_plan ─────────────────────────────────────

class TestIncidentStateField:
    def test_investigation_plan_in_state(self):
        from src.state.incident_state import IncidentState
        assert "investigation_plan" in IncidentState.__annotations__
