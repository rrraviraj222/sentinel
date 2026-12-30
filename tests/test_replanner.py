"""
Tests for Step 19 — Investigation Replanner.

Covers:
- replan() output contract (all required fields)
- Stop-early: T0 high confidence
- Stop-early: dependency pivot high confidence
- Stop-early: 2+ agents agree on root service
- Stop-early: enough root-cause evidence
- Stop-early: budget exhausted
- Add new step: evidence points to alternate service
- Add new step: dependency pivot found stronger candidate
- Add new step: GCP trace shows downstream failure
- Add new step: code agent found risky deployment
- Add new step: knowledge found uninvestigated upstream
- Skip steps: budget critical → skip low-priority
- Skip steps: expected signal already confirmed
- No replan when nothing changed
- replan_node writes replan_result and merges new_steps into plan
- replan_router: stop_now → finalize, otherwise → continue
- replan_result field in IncidentState
"""
import pytest
from src.agents.planner.replanner import replan


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _base_plan(service: str = "svc-a") -> dict:
    return {
        "reported_service": service,
        "query_type": "error",
        "steps": [
            {"step_id": 1, "agent": "gcp",       "priority": "high",   "expected_signal": "error_log signal"},
            {"step_id": 2, "agent": "k8s",       "priority": "high",   "expected_signal": "restart signal"},
            {"step_id": 3, "agent": "knowledge", "priority": "medium", "expected_signal": "dependency signal"},
            {"step_id": 4, "agent": "code",      "priority": "low",    "expected_signal": "deployment signal"},
        ],
    }


def _evidence(signal: str, service: str = "svc-a", confidence: float = 0.9, role: str = "root_cause") -> dict:
    return {"signal_type": signal, "service": service, "confidence": confidence, "evidence_role": role}


def _finding(agent: str, root_cause: str = "", confidence: float = 0.8) -> dict:
    return {"agent": agent, "suspected_root_cause": root_cause, "confidence": confidence, "evidence": [], "summary": ""}


# ── Output contract ───────────────────────────────────────────────────────────

class TestReplanOutputContract:
    def test_all_required_fields(self):
        result = replan(original_plan=_base_plan(), completed_steps=[], agent_findings=[], ranked_evidence=[])
        for field in ("should_replan", "reason", "new_steps", "steps_to_skip", "stop_now"):
            assert field in result, f"missing: {field}"

    def test_new_steps_is_list(self):
        result = replan(original_plan=_base_plan(), completed_steps=[], agent_findings=[], ranked_evidence=[])
        assert isinstance(result["new_steps"], list)

    def test_steps_to_skip_is_list(self):
        result = replan(original_plan=_base_plan(), completed_steps=[], agent_findings=[], ranked_evidence=[])
        assert isinstance(result["steps_to_skip"], list)

    def test_reason_is_string(self):
        result = replan(original_plan=_base_plan(), completed_steps=[], agent_findings=[], ranked_evidence=[])
        assert isinstance(result["reason"], str)

    def test_no_replan_when_nothing_changed(self):
        result = replan(
            original_plan=_base_plan(),
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=[],
            t0_candidate={"confidence": "low"},
            budget_status={"remaining_rounds": 4, "exhausted": False},
        )
        assert result["should_replan"] is False
        assert result["stop_now"] is False


# ── Stop-early: T0 high confidence ───────────────────────────────────────────

class TestStopEarlyT0:
    def test_stop_when_t0_high_and_enough_evidence(self):
        evidence = [_evidence("oom")] * 3
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["k8s"],
            agent_findings=[],
            ranked_evidence=evidence,
            t0_candidate={"confidence": "high", "signal_type": "oom", "root_service": "svc-a"},
        )
        assert result["stop_now"] is True
        assert result["should_replan"] is True
        assert "T0" in result["reason"] or "high" in result["reason"]

    def test_no_stop_when_t0_high_but_insufficient_evidence(self):
        result = replan(
            original_plan=_base_plan(),
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=[_evidence("oom")],  # only 1 item
            t0_candidate={"confidence": "high"},
        )
        assert result["stop_now"] is False

    def test_no_stop_when_t0_medium(self):
        # Use latency signal (not in _ROOT_CAUSE_SIGNALS) so evidence rule doesn't fire
        evidence = [_evidence("latency", role="contributing")] * 5
        result = replan(
            original_plan=_base_plan(),
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=evidence,
            t0_candidate={"confidence": "medium"},
            budget_status={"remaining_rounds": 4, "exhausted": False},
        )
        assert result["stop_now"] is False


# ── Stop-early: dependency pivot ─────────────────────────────────────────────

class TestStopEarlyPivot:
    def test_stop_when_pivot_high_and_pivoted(self):
        evidence = [_evidence("restart")] * 3
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["gcp"],
            agent_findings=[],
            ranked_evidence=evidence,
            dependency_pivot_result={
                "confidence": "high",
                "pivot_count": 1,
                "root_service": "upstream-svc",
            },
        )
        assert result["stop_now"] is True
        assert "upstream-svc" in result["reason"]

    def test_no_stop_when_pivot_high_but_no_pivot(self):
        # Use latency signal (not in _ROOT_CAUSE_SIGNALS) so evidence rule doesn't fire
        evidence = [_evidence("latency", role="contributing")] * 3
        result = replan(
            original_plan=_base_plan(),
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=evidence,
            dependency_pivot_result={"confidence": "high", "pivot_count": 0},
            budget_status={"remaining_rounds": 4, "exhausted": False},
        )
        assert result["stop_now"] is False


# ── Stop-early: agents agree ──────────────────────────────────────────────────

class TestStopEarlyAgentsAgree:
    def test_stop_when_two_agents_agree(self):
        findings = [
            _finding("gcp", root_cause="catalog-api"),
            _finding("k8s", root_cause="catalog-api"),
        ]
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["gcp", "k8s"],
            agent_findings=findings,
            ranked_evidence=[],
        )
        assert result["stop_now"] is True
        assert "catalog-api" in result["reason"]

    def test_no_stop_when_agents_disagree(self):
        findings = [
            _finding("gcp", root_cause="svc-a"),
            _finding("k8s", root_cause="svc-b"),
        ]
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["gcp", "k8s"],
            agent_findings=findings,
            ranked_evidence=[],
        )
        assert result["stop_now"] is False

    def test_no_stop_when_only_one_agent(self):
        findings = [_finding("gcp", root_cause="svc-a")]
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["gcp"],
            agent_findings=findings,
            ranked_evidence=[],
        )
        assert result["stop_now"] is False


# ── Stop-early: enough root-cause evidence ────────────────────────────────────

class TestStopEarlyEnoughEvidence:
    def test_stop_when_three_root_cause_items(self):
        evidence = [_evidence("oom", role="root_cause")] * 3
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["k8s"],
            agent_findings=[],
            ranked_evidence=evidence,
            t0_candidate={"confidence": "low"},
        )
        assert result["stop_now"] is True

    def test_no_stop_when_only_two_root_cause_items(self):
        evidence = [_evidence("oom", role="root_cause")] * 2
        result = replan(
            original_plan=_base_plan(),
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=evidence,
            t0_candidate={"confidence": "low"},
            budget_status={"remaining_rounds": 4, "exhausted": False},
        )
        assert result["stop_now"] is False


# ── Stop-early: budget exhausted ─────────────────────────────────────────────

class TestStopEarlyBudget:
    def test_stop_when_budget_exhausted_flag(self):
        result = replan(
            original_plan=_base_plan(),
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=[],
            budget_status={"exhausted": True, "remaining_rounds": 0},
        )
        assert result["stop_now"] is True
        assert "Budget" in result["reason"] or "exhausted" in result["reason"].lower()

    def test_stop_when_remaining_rounds_zero(self):
        result = replan(
            original_plan=_base_plan(),
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=[],
            budget_status={"remaining_rounds": 0, "exhausted": False},
        )
        assert result["stop_now"] is True


# ── Add new steps ─────────────────────────────────────────────────────────────

class TestAddNewSteps:
    def test_add_gcp_when_evidence_points_to_alternate_service(self):
        evidence = [_evidence("error_log", service="catalog-api", confidence=0.9, role="root_cause")]
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=evidence,
        )
        assert result["should_replan"] is True
        agents = [s["agent"] for s in result["new_steps"]]
        assert "gcp" in agents

    def test_add_knowledge_when_pivot_found_new_service(self):
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=[],
            dependency_pivot_result={
                "confidence": "medium",
                "pivot_count": 1,
                "root_service": "upstream-db",
            },
        )
        agents = [s["agent"] for s in result["new_steps"]]
        assert "knowledge" in agents

    def test_add_k8s_when_gcp_trace_shows_downstream_failure(self):
        findings = [{
            "agent": "gcp",
            "suspected_root_cause": "downstream-svc",
            "service": "svc-a",
            "confidence": 0.8,
            "evidence": [{"signal_type": "trace_failure", "service": "downstream-svc", "confidence": 0.8}],
            "summary": "",
        }]
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=["gcp"],
            agent_findings=findings,
            ranked_evidence=[],
        )
        agents = [s["agent"] for s in result["new_steps"]]
        assert "k8s" in agents

    def test_add_gcp_when_code_found_risky_deployment(self):
        findings = [{
            "agent": "code",
            "suspected_root_cause": "",
            "confidence": 0.8,
            "summary": "risky deployment found",
            "evidence": [{"signal_type": "deployment", "service": "svc-a", "confidence": 0.8}],
        }]
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=["code"],
            agent_findings=findings,
            ranked_evidence=[],
        )
        agents = [s["agent"] for s in result["new_steps"]]
        assert "gcp" in agents

    def test_add_gcp_when_knowledge_found_upstream(self):
        findings = [{
            "agent": "knowledge",
            "suspected_root_cause": "",
            "confidence": 0.7,
            "summary": "",
            "evidence": [{"signal_type": "upstream_dependency", "service": "critical-db", "confidence": 0.7}],
        }]
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=["knowledge"],
            agent_findings=findings,
            ranked_evidence=[],
        )
        agents = [s["agent"] for s in result["new_steps"]]
        assert "gcp" in agents

    def test_no_duplicate_agents_in_new_steps(self):
        """Multiple rules firing for same agent should produce only one new step."""
        evidence = [_evidence("error_log", service="catalog-api", confidence=0.9, role="root_cause")]
        findings = [{
            "agent": "code",
            "suspected_root_cause": "",
            "confidence": 0.8,
            "summary": "deployment",
            "evidence": [{"signal_type": "deployment", "service": "svc-a", "confidence": 0.8}],
        }]
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=["code"],
            agent_findings=findings,
            ranked_evidence=evidence,
        )
        agents = [s["agent"] for s in result["new_steps"]]
        assert len(agents) == len(set(agents)), "Duplicate agents in new_steps"

    def test_new_step_has_required_fields(self):
        evidence = [_evidence("error_log", service="catalog-api", confidence=0.9, role="root_cause")]
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=[],
            agent_findings=[],
            ranked_evidence=evidence,
        )
        for step in result["new_steps"]:
            for field in ("step_id", "agent", "reason", "expected_signal", "priority"):
                assert field in step, f"missing field {field} in new step"

    def test_no_new_step_for_already_completed_agent(self):
        evidence = [_evidence("error_log", service="catalog-api", confidence=0.9, role="root_cause")]
        result = replan(
            original_plan={"reported_service": "svc-a", "steps": []},
            completed_steps=["gcp"],  # already done
            agent_findings=[],
            ranked_evidence=evidence,
        )
        agents = [s["agent"] for s in result["new_steps"]]
        assert "gcp" not in agents


# ── Skip steps ────────────────────────────────────────────────────────────────

class TestSkipSteps:
    def test_skip_low_priority_when_budget_critical(self):
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["gcp", "k8s"],
            agent_findings=[],
            ranked_evidence=[],
            budget_status={"remaining_rounds": 1, "exhausted": False},
        )
        assert result["should_replan"] is True
        # low and medium priority steps should be skipped
        assert "code" in result["steps_to_skip"] or "knowledge" in result["steps_to_skip"]

    def test_skip_step_when_signal_already_confirmed(self):
        # k8s step expects "restart signal" — if restart already confirmed, skip k8s
        evidence = [{"signal_type": "restart", "service": "svc-a", "confidence": 0.9, "evidence_role": "root_cause"}]
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["gcp"],
            agent_findings=[],
            ranked_evidence=evidence,
            budget_status={"remaining_rounds": 4, "exhausted": False},
        )
        assert "k8s" in result["steps_to_skip"]

    def test_completed_steps_not_in_skip_list(self):
        result = replan(
            original_plan=_base_plan(),
            completed_steps=["gcp", "k8s"],
            agent_findings=[],
            ranked_evidence=[],
            budget_status={"remaining_rounds": 1, "exhausted": False},
        )
        assert "gcp" not in result["steps_to_skip"]
        assert "k8s" not in result["steps_to_skip"]


# ── replan_node ───────────────────────────────────────────────────────────────

class TestReplanNode:
    def test_writes_replan_result(self):
        from src.graph.nodes.replan_node import replan_node
        state = {
            "investigation_plan": _base_plan(),
            "agent_called": ["gcp"],
            "ranked_evidence": [],
            "gcp_findings": {"agent": "gcp", "suspected_root_cause": "", "evidence": [], "summary": ""},
        }
        result = replan_node(state)
        assert "replan_result" in result
        for field in ("should_replan", "reason", "new_steps", "steps_to_skip", "stop_now"):
            assert field in result["replan_result"]

    def test_merges_new_steps_into_plan(self):
        from src.graph.nodes.replan_node import replan_node
        evidence = [_evidence("error_log", service="catalog-api", confidence=0.9, role="root_cause")]
        state = {
            "investigation_plan": {"reported_service": "svc-a", "steps": []},
            "agent_called": [],
            "ranked_evidence": evidence,
        }
        result = replan_node(state)
        # If new steps were added, they should be in the updated plan
        if result["replan_result"]["new_steps"]:
            plan_agents = [s["agent"] for s in result["investigation_plan"]["steps"]]
            for step in result["replan_result"]["new_steps"]:
                assert step["agent"] in plan_agents

    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.replan_node import replan_node
        result = replan_node({})
        assert "replan_result" in result

    def test_stop_now_propagated(self):
        from src.graph.nodes.replan_node import replan_node
        evidence = [_evidence("oom", role="root_cause")] * 3
        state = {
            "investigation_plan": _base_plan(),
            "agent_called": ["k8s"],
            "ranked_evidence": evidence,
            "t0_candidate": {"confidence": "high", "signal_type": "oom", "root_service": "svc-a"},
        }
        result = replan_node(state)
        assert result["replan_result"]["stop_now"] is True


# ── replan_router ─────────────────────────────────────────────────────────────

class TestReplanRouter:
    def test_stop_now_routes_to_finalize(self):
        from src.graph.routers.replan_router import replan_router
        state = {"replan_result": {"stop_now": True}}
        assert replan_router(state) == "finalize"

    def test_continue_when_not_stop_now(self):
        from src.graph.routers.replan_router import replan_router
        state = {"replan_result": {"stop_now": False}}
        assert replan_router(state) == "continue"

    def test_continue_when_no_replan_result(self):
        from src.graph.routers.replan_router import replan_router
        assert replan_router({}) == "continue"


# ── IncidentState has replan_result ──────────────────────────────────────────

class TestIncidentStateField:
    def test_replan_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "replan_result" in IncidentState.__annotations__
