"""
Tests for Production Step 6 — investigation budget + stop conditions.

Covers:
- Budget constants (all 6 limits)
- BudgetState dataclass (to_dict, from_dict)
- is_exhausted: graph_rounds, agent_calls, dep_pivots, exhausted flag
- should_stop_early: T0 high confidence, pivot high confidence,
                     agents agree, enough evidence, budget exhausted
- increment_agent_calls
- build_exhausted_budget
- exhausted_message content
- budget_check_node graph node
- early_stop_router
- budget_node (existing node uses new constants)
"""
import pytest
from src.graph.budget import (
    MAX_AGENT_CALLS, MAX_TOOL_CALLS_PER_AGENT, MAX_DEPENDENCY_PIVOTS,
    MAX_RAW_LOG_LINES, MAX_EVIDENCE_ITEMS, MAX_GRAPH_ROUNDS,
    BudgetState, is_exhausted, should_stop_early,
    increment_agent_calls, build_exhausted_budget, exhausted_message,
    _agents_agree,
)


# ── Constants ─────────────────────────────────────────────────────────────────

class TestBudgetConstants:
    def test_max_agent_calls(self):
        assert MAX_AGENT_CALLS == 4

    def test_max_tool_calls_per_agent(self):
        assert MAX_TOOL_CALLS_PER_AGENT == 5

    def test_max_dependency_pivots(self):
        assert MAX_DEPENDENCY_PIVOTS == 3

    def test_max_raw_log_lines(self):
        assert MAX_RAW_LOG_LINES == 200

    def test_max_evidence_items(self):
        assert MAX_EVIDENCE_ITEMS == 50

    def test_max_graph_rounds(self):
        assert MAX_GRAPH_ROUNDS == 6


# ── BudgetState ───────────────────────────────────────────────────────────────

class TestBudgetState:
    def test_defaults(self):
        b = BudgetState()
        assert b.agent_calls == 0
        assert b.tool_calls == {}
        assert b.dependency_pivots == 0
        assert b.graph_rounds == 0
        assert b.stop_reason is None
        assert b.exhausted is False

    def test_to_dict_has_all_fields(self):
        b = BudgetState()
        d = b.to_dict()
        for field in ("agent_calls", "tool_calls", "dependency_pivots",
                      "graph_rounds", "stop_reason", "exhausted"):
            assert field in d

    def test_from_dict_roundtrip(self):
        b = BudgetState(agent_calls=2, graph_rounds=3, stop_reason="test")
        d = b.to_dict()
        b2 = BudgetState.from_dict(d)
        assert b2.agent_calls == 2
        assert b2.graph_rounds == 3
        assert b2.stop_reason == "test"

    def test_from_dict_legacy_current_round(self):
        """from_dict must handle legacy 'current_round' key."""
        d = {"current_round": 4, "agent_calls": 1}
        b = BudgetState.from_dict(d)
        assert b.graph_rounds == 4


# ── is_exhausted ──────────────────────────────────────────────────────────────

class TestIsExhausted:
    def test_not_exhausted_when_empty(self):
        exhausted, reason = is_exhausted({})
        assert not exhausted

    def test_exhausted_when_graph_rounds_at_max(self):
        exhausted, reason = is_exhausted({"graph_rounds": MAX_GRAPH_ROUNDS})
        assert exhausted
        assert "graph rounds" in reason

    def test_exhausted_when_agent_calls_at_max(self):
        exhausted, reason = is_exhausted({"agent_calls": MAX_AGENT_CALLS})
        assert exhausted
        assert "agent calls" in reason

    def test_exhausted_when_dep_pivots_at_max(self):
        exhausted, reason = is_exhausted({"dependency_pivots": MAX_DEPENDENCY_PIVOTS})
        assert exhausted
        assert "dependency pivots" in reason

    def test_exhausted_flag_respected(self):
        exhausted, reason = is_exhausted({"exhausted": True, "stop_reason": "manual stop"})
        assert exhausted
        assert "manual stop" in reason

    def test_not_exhausted_below_limits(self):
        budget = {
            "graph_rounds": MAX_GRAPH_ROUNDS - 1,
            "agent_calls": MAX_AGENT_CALLS - 1,
            "dependency_pivots": MAX_DEPENDENCY_PIVOTS - 1,
        }
        exhausted, _ = is_exhausted(budget)
        assert not exhausted


# ── should_stop_early ─────────────────────────────────────────────────────────

class TestShouldStopEarly:
    def _evidence(self, n=5, role="root_cause"):
        return [{"service": f"svc-{i}", "signal_type": "oom",
                 "evidence_role": role, "rank_score": 0.9} for i in range(n)]

    def test_no_stop_when_nothing_set(self):
        stop, reason = should_stop_early(
            budget={}, t0_candidate={}, dependency_pivot_result={},
            ranked_evidence=[], agent_findings=[],
        )
        assert not stop

    def test_stops_when_budget_exhausted(self):
        stop, reason = should_stop_early(
            budget={"graph_rounds": MAX_GRAPH_ROUNDS},
            t0_candidate={}, dependency_pivot_result={},
            ranked_evidence=[], agent_findings=[],
        )
        assert stop
        assert "graph rounds" in reason

    def test_stops_when_t0_high_confidence_with_evidence(self):
        stop, reason = should_stop_early(
            budget={},
            t0_candidate={"confidence": "high", "t0_service": "catalog-api"},
            dependency_pivot_result={},
            ranked_evidence=self._evidence(5),
            agent_findings=[],
        )
        assert stop
        assert "T0" in reason

    def test_no_stop_when_t0_high_but_no_evidence(self):
        stop, _ = should_stop_early(
            budget={},
            t0_candidate={"confidence": "high"},
            dependency_pivot_result={},
            ranked_evidence=[],  # no evidence
            agent_findings=[],
        )
        assert not stop

    def test_no_stop_when_t0_medium_confidence(self):
        stop, _ = should_stop_early(
            budget={},
            t0_candidate={"confidence": "medium"},
            dependency_pivot_result={},
            ranked_evidence=self._evidence(5),
            agent_findings=[],
        )
        assert not stop

    def test_stops_when_pivot_high_confidence_with_pivot(self):
        stop, reason = should_stop_early(
            budget={},
            t0_candidate={},
            dependency_pivot_result={
                "confidence": "high",
                "pivot_count": 2,
                "root_service": "catalog-api",
            },
            ranked_evidence=self._evidence(5),
            agent_findings=[],
        )
        assert stop
        assert "pivot" in reason.lower()

    def test_no_stop_when_pivot_high_but_no_actual_pivot(self):
        stop, _ = should_stop_early(
            budget={},
            t0_candidate={},
            dependency_pivot_result={"confidence": "high", "pivot_count": 0},
            ranked_evidence=self._evidence(5),
            agent_findings=[],
        )
        assert not stop

    def test_stops_when_agents_agree(self):
        agent_findings = [
            {"agent": "k8s", "suspected_root_cause": "catalog-api oom"},
            {"agent": "gcp", "suspected_root_cause": "catalog-api oom"},
        ]
        stop, reason = should_stop_early(
            budget={},
            t0_candidate={},
            dependency_pivot_result={},
            ranked_evidence=self._evidence(3),
            agent_findings=agent_findings,
        )
        assert stop
        assert "agree" in reason

    def test_no_stop_when_only_one_agent(self):
        agent_findings = [
            {"agent": "k8s", "suspected_root_cause": "catalog-api oom"},
        ]
        stop, _ = should_stop_early(
            budget={},
            t0_candidate={},
            dependency_pivot_result={},
            ranked_evidence=self._evidence(3),
            agent_findings=agent_findings,
        )
        assert not stop

    def test_stops_when_enough_root_cause_evidence(self):
        evidence = self._evidence(10, role="root_cause")  # 10 root-cause items
        stop, reason = should_stop_early(
            budget={},
            t0_candidate={},
            dependency_pivot_result={},
            ranked_evidence=evidence,
            agent_findings=[],
        )
        assert stop
        assert "evidence" in reason.lower()


# ── increment_agent_calls ─────────────────────────────────────────────────────

class TestIncrementAgentCalls:
    def test_increments_agent_calls(self):
        budget = {"agent_calls": 1}
        updated = increment_agent_calls(budget, "k8s")
        assert updated["agent_calls"] == 2

    def test_increments_graph_rounds(self):
        budget = {"graph_rounds": 2}
        updated = increment_agent_calls(budget, "gcp")
        assert updated["graph_rounds"] == 3

    def test_sets_exhausted_at_max_rounds(self):
        budget = {"graph_rounds": MAX_GRAPH_ROUNDS - 1, "agent_calls": 0}
        updated = increment_agent_calls(budget, "k8s")
        assert updated["exhausted"] is True

    def test_sets_exhausted_at_max_agents(self):
        budget = {"agent_calls": MAX_AGENT_CALLS - 1, "graph_rounds": 0}
        updated = increment_agent_calls(budget, "k8s")
        assert updated["exhausted"] is True

    def test_remaining_rounds_decrements(self):
        budget = {"graph_rounds": 2}
        updated = increment_agent_calls(budget, "k8s")
        assert updated["remaining_rounds"] == MAX_GRAPH_ROUNDS - 3


# ── build_exhausted_budget ────────────────────────────────────────────────────

class TestBuildExhaustedBudget:
    def test_sets_exhausted_true(self):
        result = build_exhausted_budget("test reason", {})
        assert result["exhausted"] is True

    def test_sets_stop_reason(self):
        result = build_exhausted_budget("max rounds reached", {})
        assert result["stop_reason"] == "max rounds reached"

    def test_sets_remaining_rounds_zero(self):
        result = build_exhausted_budget("test", {"remaining_rounds": 3})
        assert result["remaining_rounds"] == 0


# ── exhausted_message ─────────────────────────────────────────────────────────

class TestExhaustedMessage:
    def test_contains_stop_reason(self):
        msg = exhausted_message("max agent calls reached")
        assert "max agent calls reached" in msg

    def test_contains_budget_warning(self):
        msg = exhausted_message("test")
        assert "Investigation stopped" in msg

    def test_contains_available_evidence_note(self):
        msg = exhausted_message("test")
        assert "available evidence" in msg


# ── _agents_agree ─────────────────────────────────────────────────────────────

class TestAgentsAgree:
    def test_two_agents_same_rc(self):
        findings = [
            {"agent": "k8s", "suspected_root_cause": "catalog-api oom"},
            {"agent": "gcp", "suspected_root_cause": "catalog-api oom"},
        ]
        assert _agents_agree(findings, []) is True

    def test_two_agents_different_rc(self):
        findings = [
            {"agent": "k8s", "suspected_root_cause": "catalog-api oom"},
            {"agent": "gcp", "suspected_root_cause": "inventory-api timeout"},
        ]
        assert _agents_agree(findings, []) is False

    def test_one_agent_no_agreement(self):
        findings = [{"agent": "k8s", "suspected_root_cause": "catalog-api oom"}]
        assert _agents_agree(findings, []) is False

    def test_empty_findings(self):
        assert _agents_agree([], []) is False

    def test_unknown_rc_ignored(self):
        findings = [
            {"agent": "k8s", "suspected_root_cause": "unknown"},
            {"agent": "gcp", "suspected_root_cause": "unknown"},
        ]
        assert _agents_agree(findings, []) is False


# ── budget_check_node ─────────────────────────────────────────────────────────

class TestBudgetCheckNode:
    def test_writes_budget_stop_early(self):
        from src.graph.nodes.budget_check_node import budget_check_node
        state = {
            "investigation_budget": {"graph_rounds": MAX_GRAPH_ROUNDS},
            "ranked_evidence": [],
            "t0_candidate": {},
            "dependency_pivot_result": {},
        }
        result = budget_check_node(state)
        assert "budget_stop_early" in result
        assert result["budget_stop_early"] is True

    def test_writes_budget_stop_reason(self):
        from src.graph.nodes.budget_check_node import budget_check_node
        state = {
            "investigation_budget": {"graph_rounds": MAX_GRAPH_ROUNDS},
            "ranked_evidence": [],
        }
        result = budget_check_node(state)
        assert "budget_stop_reason" in result
        assert len(result["budget_stop_reason"]) > 0

    def test_no_stop_when_budget_ok(self):
        from src.graph.nodes.budget_check_node import budget_check_node
        state = {
            "investigation_budget": {"graph_rounds": 1, "agent_calls": 1},
            "ranked_evidence": [],
            "t0_candidate": {"confidence": "low"},
            "dependency_pivot_result": {},
        }
        result = budget_check_node(state)
        assert result["budget_stop_early"] is False

    def test_stops_on_t0_high_confidence(self):
        from src.graph.nodes.budget_check_node import budget_check_node
        evidence = [{"service": f"svc-{i}", "signal_type": "oom",
                     "evidence_role": "root_cause", "rank_score": 0.9}
                    for i in range(5)]
        state = {
            "investigation_budget": {"graph_rounds": 1},
            "ranked_evidence": evidence,
            "t0_candidate": {"confidence": "high", "t0_service": "catalog-api"},
            "dependency_pivot_result": {},
        }
        result = budget_check_node(state)
        assert result["budget_stop_early"] is True

    def test_updates_investigation_budget(self):
        from src.graph.nodes.budget_check_node import budget_check_node
        state = {"investigation_budget": {"graph_rounds": 2}}
        result = budget_check_node(state)
        assert "investigation_budget" in result
        assert result["investigation_budget"]["graph_rounds"] >= 3

    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.budget_check_node import budget_check_node
        result = budget_check_node({})
        assert "budget_stop_early" in result


# ── early_stop_router ─────────────────────────────────────────────────────────

class TestEarlyStopRouter:
    def test_routes_finalize_when_stop_early(self):
        from src.graph.routers.early_stop_router import early_stop_router
        assert early_stop_router({"budget_stop_early": True}) == "finalize"

    def test_routes_continue_when_not_stopping(self):
        from src.graph.routers.early_stop_router import early_stop_router
        assert early_stop_router({"budget_stop_early": False}) == "continue"

    def test_routes_continue_when_field_missing(self):
        from src.graph.routers.early_stop_router import early_stop_router
        assert early_stop_router({}) == "continue"


# ── budget_node (existing node) ───────────────────────────────────────────────

class TestBudgetNode:
    def test_increments_rounds(self):
        from src.graph.nodes.budget import budget_node
        state = {"investigation_budget": {"graph_rounds": 2, "agent_calls": 1}}
        result = budget_node(state)
        assert result["investigation_rounds"] >= 3

    def test_sets_exhausted_at_max(self):
        from src.graph.nodes.budget import budget_node
        state = {"investigation_budget": {"graph_rounds": MAX_GRAPH_ROUNDS - 1, "agent_calls": 0}}
        result = budget_node(state)
        assert result["investigation_budget"]["exhausted"] is True

    def test_returns_investigation_budget(self):
        from src.graph.nodes.budget import budget_node
        result = budget_node({})
        assert "investigation_budget" in result
        assert "investigation_rounds" in result
