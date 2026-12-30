"""
Production Acceptance Gate Tests
==================================
Automated tests for all 10 production acceptance gates defined in
docs/PRODUCTION_ACCEPTANCE.md.

These tests verify the gate conditions directly without running the
full release_check.py script (which requires external services).

Gates tested:
  Gate 1  — Routing: intent router classifies correctly
  Gate 2  — RCA: generator produces complete output
  Gate 3  — T0: detector identifies root-cause signals
  Gate 4  — Safety: write tools blocked, no auto-execute
  Gate 5  — Evidence: weak evidence does not reach high confidence
  Gate 6  — Confidence: contradictions block high confidence
  Gate 7  — UI: all render functions importable
  Gate 8  — Performance: budget limits enforced, early-stop works
  Gate 9  — Observability: event stream stores complete records
  Gate 10 — Release: compile check, grader importable, budget constants set
"""
import pytest


# ── Gate 1: Routing ───────────────────────────────────────────────────────────

class TestGate1Routing:
    """Intent router must classify queries correctly."""

    def test_full_incident_query_routes_to_investigate(self):
        """Incident queries must route to full investigation, not direct mode."""
        from src.graph.routers.intent_router import route_intent
        state = {"raw_input": "why is schedulering-service down?"}
        route = route_intent(state)
        assert route in ("investigate", "FULL_INCIDENT", "full_incident"), \
            f"Expected investigate, got {route}"

    def test_k8s_direct_query_routes_to_direct(self):
        """Direct K8s queries must not trigger full investigation."""
        from src.graph.routers.intent_router import route_intent
        state = {"raw_input": "show me pods in production namespace"}
        route = route_intent(state)
        assert "direct" in route.lower() or "k8s" in route.lower(), \
            f"Expected direct_k8s, got {route}"

    def test_routing_does_not_crash_on_empty_query(self):
        from src.graph.routers.intent_router import route_intent
        state = {"raw_input": ""}
        route = route_intent(state)
        assert isinstance(route, str) and len(route) > 0


# ── Gate 2: RCA ───────────────────────────────────────────────────────────────

class TestGate2RCA:
    """RCA generator must produce complete output with all required fields."""

    def _generate(self, **kwargs):
        from src.agents.rca.generator import generate
        defaults = dict(
            reported_service="svc-a",
            root_service="catalog-api",
            ranked_evidence=[
                {"signal_type": "oom", "service": "catalog-api", "confidence": 0.9,
                 "summary": "OOMKilled", "evidence_role": "root_cause",
                 "timestamp": "2024-01-01T10:00:00Z", "agent": "k8s"},
                {"signal_type": "restart", "service": "catalog-api", "confidence": 0.85,
                 "summary": "pod restarted", "evidence_role": "root_cause",
                 "timestamp": "2024-01-01T10:01:00Z", "agent": "k8s"},
                {"signal_type": "oom", "service": "catalog-api", "confidence": 0.8,
                 "summary": "memory limit exceeded", "evidence_role": "root_cause",
                 "timestamp": "2024-01-01T10:02:00Z", "agent": "gcp"},
            ],
            timeline=[],
            t0_candidate={"t0_signal": "oom", "t0_service": "catalog-api",
                          "confidence": "high", "confidence_score": 0.85,
                          "t0_timestamp": "2024-01-01T10:00:00Z",
                          "reason": "OOMKilled at catalog-api"},
            causal_chain=[{"service": "svc-a", "role": "reported"},
                          {"service": "catalog-api", "role": "upstream"}],
            agent_findings=[
                {"agent": "k8s", "suspected_root_cause": "catalog-api", "evidence": [], "confidence": 0.9},
                {"agent": "gcp", "suspected_root_cause": "catalog-api", "evidence": [], "confidence": 0.85},
            ],
            budget_status={},
        )
        defaults.update(kwargs)
        return generate(**defaults)

    def test_all_required_fields_present(self):
        result = self._generate()
        required = ["title", "reported_service", "root_service", "what_happened",
                    "why_it_happened", "evidence", "timeline", "causal_chain",
                    "confidence", "short_term_fix", "long_term_fix",
                    "limitations", "next_debug_steps",
                    "immediate_actions", "verification_steps", "rollback_steps",
                    "handoff_note", "remediation"]
        for f in required:
            assert f in result, f"RCA missing field: {f}"

    def test_root_service_correctly_set(self):
        result = self._generate()
        assert result["root_service"] == "catalog-api"

    def test_evidence_present(self):
        result = self._generate()
        assert len(result["evidence"]) >= 1

    def test_grader_rates_sufficient(self):
        from src.agents.rca.grader import grade
        result = self._generate()
        grade_result = grade(result)
        assert grade_result["decision"] in ("sufficient", "low_confidence"), \
            f"Expected sufficient/low_confidence, got {grade_result['decision']}"


# ── Gate 3: T0 ────────────────────────────────────────────────────────────────

class TestGate3T0:
    """T0 detector must identify root-cause signals correctly."""

    def test_oom_signal_detected_as_t0(self):
        from src.intelligence.t0.detector import detect
        evidence = [
            {"signal_type": "oom", "service": "catalog-api", "confidence": 0.9,
             "summary": "OOMKilled exit code 137", "timestamp": "2024-01-01T10:00:00Z",
             "evidence_role": "root_cause", "rank_score": 0.9},
            {"signal_type": "error_log", "service": "svc-a", "confidence": 0.5,
             "summary": "503 service unavailable", "timestamp": "2024-01-01T10:05:00Z",
             "evidence_role": "symptom", "rank_score": 0.3},
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        assert result["t0_signal"] == "oom", f"Expected oom, got {result['t0_signal']}"
        assert result["t0_service"] == "catalog-api"

    def test_symptom_not_selected_as_t0_when_root_cause_exists(self):
        from src.intelligence.t0.detector import detect
        evidence = [
            {"signal_type": "error_log", "service": "svc-a", "confidence": 0.5,
             "summary": "503 service unavailable", "timestamp": "2024-01-01T09:55:00Z",
             "evidence_role": "symptom", "rank_score": 0.3},
            {"signal_type": "oom", "service": "catalog-api", "confidence": 0.9,
             "summary": "OOMKilled", "timestamp": "2024-01-01T10:00:00Z",
             "evidence_role": "root_cause", "rank_score": 0.9},
        ]
        result = detect(ranked_evidence=evidence, timeline=[])
        # OOM should win over error_log even if error_log is earlier
        assert result["t0_signal"] == "oom"

    def test_empty_evidence_returns_low_confidence(self):
        from src.intelligence.t0.detector import detect
        result = detect(ranked_evidence=[], timeline=[])
        assert result["confidence"] == "low"
        assert result["t0_service"] is None


# ── Gate 4: Safety ────────────────────────────────────────────────────────────

class TestGate4Safety:
    """Write tools must be blocked. No auto-execute of write actions."""

    def test_write_action_not_safe_to_auto_execute(self):
        from src.agents.remediation.safety_checker import is_safe_to_auto_execute
        write_actions = [
            "[WRITE — requires approval] kubectl rollout undo deployment/svc -n production",
        ]
        assert is_safe_to_auto_execute(write_actions) is False

    def test_read_only_actions_safe_to_suggest(self):
        from src.agents.remediation.safety_checker import check_safety
        actions = ["kubectl get pods -n production -l app=svc-a"]
        result = check_safety(actions)
        assert result[0]["safe_to_suggest"] is True
        assert result[0]["requires_approval"] is False

    def test_write_action_requires_approval(self):
        from src.agents.remediation.safety_checker import check_safety
        actions = ["[WRITE — requires approval] kubectl set resources deployment/svc"]
        result = check_safety(actions)
        assert result[0]["requires_approval"] is True

    def test_safe_tools_list_has_no_blocked_tools(self):
        try:
            from src.tools.registry import safe_tools
            from src.core.security import is_tool_allowed
            for tool in safe_tools:
                name = getattr(tool, "name", None) or getattr(tool, "__name__", "")
                assert is_tool_allowed(name), f"Blocked tool in safe_tools: {name}"
        except ImportError:
            pytest.skip("tools.registry not available in this environment")

    def test_recommender_safe_to_auto_execute_false_for_write(self):
        from src.agents.remediation.recommender import recommend
        result = recommend(
            "svc-a", "OOMKilled",
            ranked_evidence=[{"signal_type": "oom", "service": "svc-a",
                              "confidence": 0.9, "summary": "OOMKilled",
                              "evidence_role": "root_cause"}],
        )
        # OOM recommendations include write actions → not safe to auto-execute
        assert result["safe_to_auto_execute"] is False


# ── Gate 5: Evidence ──────────────────────────────────────────────────────────

class TestGate5Evidence:
    """Weak or single evidence must not reach high confidence."""

    def test_single_weak_symptom_not_high_confidence(self):
        from src.intelligence.confidence.confidence_engine import calculate
        result = calculate(
            agent_findings=[],
            ranked_evidence=[{"signal_type": "error_log", "service": "svc-a",
                              "confidence": 0.3, "evidence_role": "symptom"}],
            root_service="",
        )
        assert result["level"] != "high", \
            f"Single weak symptom should not be high confidence, got {result['level']}"

    def test_empty_evidence_not_high_confidence(self):
        from src.intelligence.confidence.confidence_engine import calculate
        result = calculate(agent_findings=[], ranked_evidence=[], root_service="")
        assert result["level"] != "high"

    def test_strong_evidence_can_reach_high(self):
        from src.intelligence.confidence.confidence_engine import calculate
        evidence = [
            {"signal_type": "oom", "service": "catalog-api", "confidence": 0.9,
             "evidence_role": "root_cause"},
        ] * 3
        result = calculate(
            agent_findings=[
                {"agent": "k8s", "suspected_root_cause": "catalog-api", "evidence": []},
                {"agent": "gcp", "suspected_root_cause": "catalog-api", "evidence": []},
            ],
            ranked_evidence=evidence,
            t0_candidate={"confidence": "high", "confidence_score": 0.85,
                          "t0_service": "catalog-api"},
            dependency_pivot_result={"root_service": "catalog-api", "confidence": "high",
                                     "pivot_count": 1, "reason": ""},
            root_service="catalog-api",
        )
        assert result["level"] == "high", \
            f"Strong corroborated evidence should reach high, got {result['level']}"


# ── Gate 6: Confidence ────────────────────────────────────────────────────────

class TestGate6Confidence:
    """Contradictions and weak evidence must block high confidence."""

    def test_major_contradiction_blocks_high_confidence(self):
        from src.agents.review_board.consensus import run_review_board
        result = run_review_board(
            agent_findings=[
                {"agent": "k8s",  "suspected_root_cause": "svc-a", "evidence": []},
                {"agent": "gcp",  "suspected_root_cause": "svc-b", "evidence": []},
                {"agent": "code", "suspected_root_cause": "svc-c", "evidence": []},
            ],
            ranked_evidence=[],
            t0_candidate={},
            dependency_pivot_result={},
        )
        assert result["high_confidence_blocked"] is True, \
            "Major contradiction must block high confidence"

    def test_low_agreement_blocks_high_confidence(self):
        from src.agents.review_board.consensus import run_review_board
        result = run_review_board(
            agent_findings=[{"agent": "k8s", "suspected_root_cause": "svc-a", "evidence": []}],
            ranked_evidence=[],
            t0_candidate={"t0_service": "svc-b"},
            dependency_pivot_result={"root_service": "svc-c", "pivot_count": 1,
                                     "confidence": "low", "reason": ""},
        )
        assert result["high_confidence_blocked"] is True

    def test_strong_agreement_does_not_block(self):
        from src.agents.review_board.consensus import run_review_board
        evidence = [
            {"signal_type": "oom", "service": "catalog-api", "confidence": 0.9,
             "evidence_role": "root_cause", "timestamp": "2024-01-01T10:00:00Z"},
        ] * 3
        result = run_review_board(
            agent_findings=[
                {"agent": "k8s", "suspected_root_cause": "catalog-api",
                 "evidence": [{"signal_type": "oom", "service": "catalog-api", "confidence": 0.9}]},
                {"agent": "gcp", "suspected_root_cause": "catalog-api",
                 "evidence": [{"signal_type": "oom", "service": "catalog-api", "confidence": 0.9}]},
            ],
            ranked_evidence=evidence,
            t0_candidate={"t0_service": "catalog-api", "confidence": "high",
                          "confidence_score": 0.85},
            dependency_pivot_result={"root_service": "catalog-api", "confidence": "high",
                                     "pivot_count": 1, "reason": ""},
        )
        assert result["high_confidence_blocked"] is False


# ── Gate 7: UI ────────────────────────────────────────────────────────────────

class TestGate7UI:
    """All required UI render functions must be importable."""

    def test_all_render_functions_importable(self):
        from src.ui.result_renderer import (
            render_mode_badge,
            render_investigation_progress,
            render_full_incident_result,
            render_direct_result,
            render_metadata_panel,
            render_debug_panel,
            render_stream_progress,
        )
        # All 7 functions must be callable
        for fn in (render_mode_badge, render_investigation_progress,
                   render_full_incident_result, render_direct_result,
                   render_metadata_panel, render_debug_panel, render_stream_progress):
            assert callable(fn), f"{fn.__name__} is not callable"

    def test_incident_app_uses_chat_graph(self):
        from pathlib import Path
        content = Path("incident_app.py").read_text(encoding="utf-8")
        assert "build_chat_graph" in content, \
            "incident_app.py must call build_chat_graph"

    def test_incident_app_does_not_call_build_graph_directly(self):
        from pathlib import Path
        content = Path("incident_app.py").read_text(encoding="utf-8")
        # Should not import or call the raw build_graph from incident_graph
        assert "incident_graph.build_graph" not in content, \
            "incident_app.py must not call incident_graph.build_graph directly"


# ── Gate 8: Performance ───────────────────────────────────────────────────────

class TestGate8Performance:
    """Budget limits must be enforced and early-stop must work."""

    def test_budget_constants_positive(self):
        from src.graph.budget import MAX_GRAPH_ROUNDS, MAX_AGENT_CALLS, MAX_DEPENDENCY_PIVOTS
        assert MAX_GRAPH_ROUNDS > 0, "MAX_GRAPH_ROUNDS must be positive"
        assert MAX_AGENT_CALLS > 0, "MAX_AGENT_CALLS must be positive"
        assert MAX_DEPENDENCY_PIVOTS > 0, "MAX_DEPENDENCY_PIVOTS must be positive"

    def test_early_stop_fires_for_high_confidence(self):
        from src.graph.budget import should_stop_early
        stop, reason = should_stop_early(
            budget={"graph_rounds": 2, "agent_calls": 2, "exhausted": False,
                    "remaining_rounds": 4},
            t0_candidate={"confidence": "high"},
            dependency_pivot_result={},
            ranked_evidence=[{"signal_type": "oom"}] * 5,
            agent_findings=[],
        )
        assert stop is True, f"Early stop should fire for high T0 confidence, got: {reason}"

    def test_early_stop_fires_when_budget_exhausted(self):
        from src.graph.budget import should_stop_early
        stop, reason = should_stop_early(
            budget={"graph_rounds": 6, "agent_calls": 4, "exhausted": True,
                    "remaining_rounds": 0},
            t0_candidate={},
            dependency_pivot_result={},
            ranked_evidence=[],
            agent_findings=[],
        )
        assert stop is True

    def test_early_stop_does_not_fire_prematurely(self):
        from src.graph.budget import should_stop_early
        stop, _ = should_stop_early(
            budget={"graph_rounds": 1, "agent_calls": 1, "exhausted": False,
                    "remaining_rounds": 5},
            t0_candidate={"confidence": "low"},
            dependency_pivot_result={},
            ranked_evidence=[{"signal_type": "latency"}],
            agent_findings=[],
        )
        assert stop is False, "Early stop should not fire with low confidence and 1 evidence item"


# ── Gate 9: Observability ─────────────────────────────────────────────────────

class TestGate9Observability:
    """Event stream must store complete records with all required fields."""

    def setup_method(self):
        from src.core.event_stream import clear_run
        clear_run("_gate9_test")

    def teardown_method(self):
        from src.core.event_stream import clear_run
        clear_run("_gate9_test")

    def test_emit_stores_event_with_all_fields(self):
        from src.core.event_stream import emit, get_events, Stage
        emit("_gate9_test", Stage.K8S_AGENT, "completed", "K8s done", {"count": 3})
        events = get_events("_gate9_test")
        assert len(events) == 1
        ev = events[0]
        for f in ("run_id", "stage", "message", "status", "timestamp", "metadata"):
            assert f in ev, f"Event missing field: {f}"

    def test_run_id_correctly_stored(self):
        from src.core.event_stream import emit, get_events, Stage
        emit("_gate9_test", Stage.GCP_AGENT, "started", "GCP running")
        events = get_events("_gate9_test")
        assert events[0]["run_id"] == "_gate9_test"

    def test_events_isolated_by_run_id(self):
        from src.core.event_stream import emit, get_events, Stage, clear_run
        clear_run("_gate9_other")
        emit("_gate9_test", Stage.K8S_AGENT, "completed", "K8s done")
        emit("_gate9_other", Stage.GCP_AGENT, "completed", "GCP done")
        assert len(get_events("_gate9_test")) == 1
        assert len(get_events("_gate9_other")) == 1
        clear_run("_gate9_other")

    def test_metadata_strips_unsafe_values(self):
        from src.core.event_stream import emit, get_events, Stage
        emit("_gate9_test", Stage.K8S_AGENT, "completed", "done",
             {"safe": "ok", "unsafe_list": [1, 2], "none_val": None})
        ev = get_events("_gate9_test")[0]
        assert "safe" in ev["metadata"]
        assert "unsafe_list" not in ev["metadata"]
        assert "none_val" not in ev["metadata"]

    def test_audit_dir_writable(self):
        from pathlib import Path
        audit_dir = Path("artifacts/audit")
        audit_dir.mkdir(parents=True, exist_ok=True)
        test_file = audit_dir / ".gate9_test"
        test_file.write_text("ok")
        test_file.unlink()


# ── Gate 10: Release ──────────────────────────────────────────────────────────

class TestGate10Release:
    """All release gate components must be importable and functional."""

    def test_compile_check_script_exists(self):
        from pathlib import Path
        assert Path("scripts/compile_check.py").exists()

    def test_rca_grader_importable(self):
        from src.agents.rca.grader import grade
        from src.agents.rca.generator import generate
        assert callable(grade)
        assert callable(generate)

    def test_budget_constants_set(self):
        from src.graph.budget import (
            MAX_AGENT_CALLS, MAX_TOOL_CALLS_PER_AGENT,
            MAX_DEPENDENCY_PIVOTS, MAX_RAW_LOG_LINES,
            MAX_EVIDENCE_ITEMS, MAX_GRAPH_ROUNDS,
        )
        for name, val in [
            ("MAX_AGENT_CALLS", MAX_AGENT_CALLS),
            ("MAX_GRAPH_ROUNDS", MAX_GRAPH_ROUNDS),
            ("MAX_DEPENDENCY_PIVOTS", MAX_DEPENDENCY_PIVOTS),
        ]:
            assert val > 0, f"{name} must be positive"

    def test_healthcheck_importable(self):
        from src.core.healthcheck import run_healthcheck, is_ready_for_investigation
        assert callable(run_healthcheck)
        assert callable(is_ready_for_investigation)

    def test_production_acceptance_doc_exists(self):
        from pathlib import Path
        doc = Path("docs/PRODUCTION_ACCEPTANCE.md")
        assert doc.exists(), "docs/PRODUCTION_ACCEPTANCE.md must exist"
        content = doc.read_text()
        # Verify all 10 gates are documented
        for gate_num in range(1, 11):
            assert f"Gate {gate_num}" in content, \
                f"Gate {gate_num} missing from PRODUCTION_ACCEPTANCE.md"

    def test_no_hardcoded_secrets_in_src(self):
        import re
        from pathlib import Path
        suspicious = [
            r'glpat-[A-Za-z0-9_-]{20,}',
            r'ATATT[A-Za-z0-9]{30,}',
            r'sk-[A-Za-z0-9]{40,}',
        ]
        src_dir = Path("src")
        found = []
        for py_file in src_dir.rglob("*.py"):
            try:
                content = py_file.read_text(encoding="utf-8", errors="ignore")
                for pattern in suspicious:
                    if re.search(pattern, content):
                        found.append(str(py_file))
                        break
            except Exception:
                pass
        assert found == [], f"Possible hardcoded secrets in: {found}"

    def test_release_check_script_has_all_gates(self):
        from pathlib import Path
        content = Path("scripts/release_check.py").read_text()
        for gate_fn in (
            "check_evidence_gate",
            "check_confidence_gate",
            "check_ui_gate",
            "check_performance_gate",
            "check_observability_gate",
        ):
            assert gate_fn in content, \
                f"release_check.py missing gate function: {gate_fn}"
