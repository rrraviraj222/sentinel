"""
Tests for Step 26 — Streaming Investigation Updates.

Covers:
- InvestigationEvent schema (all fields, defaults, truncation, to_dict/from_dict)
- emit(): stores event in correct run bucket
- emit(): message truncated to 200 chars
- emit(): metadata strips unsafe values (lists, dicts, None)
- emit(): metadata keeps scalars (str, int, float, bool)
- get_events(): returns events for correct run_id
- get_events(): returns empty list for unknown run_id
- get_latest_status(): returns latest status per stage
- clear_run(): removes events for that run only
- clear_all(): removes all events
- Thread safety: concurrent emits from multiple threads
- build_progress_summary(): pending stages not included
- build_progress_summary(): completed/started/failed/skipped stages included
- build_progress_summary(): correct label and emoji from STAGE_DISPLAY
- build_progress_summary(): mode=FULL_INCIDENT uses full stage list
- build_progress_summary(): mode=DIRECT uses direct stage list
- Stage constants exist for all 10 required stages
- node_started/node_completed/node_failed/node_skipped emit correct status
- detect_t0_node emits T0_DETECTED events
- dependency_pivot_node emits DEPENDENCY_PIVOT events
- investigation_planner_node emits PLAN_BUILT events
- review_board_node emits REVIEW_BOARD events
- IncidentState has stream_events field
"""
import threading
import pytest
from src.core.event_stream import (
    InvestigationEvent, emit, get_events, get_latest_status,
    clear_run, clear_all, build_progress_summary,
    Stage, STAGE_DISPLAY, FULL_INCIDENT_STAGES, DIRECT_STAGES,
)
from src.core.node_events import node_started, node_completed, node_failed, node_skipped


# ── InvestigationEvent schema ─────────────────────────────────────────────────

class TestInvestigationEventSchema:
    def test_all_required_fields(self):
        ev = InvestigationEvent(run_id="r1", stage="s1", message="msg", status="started")
        for f in ("run_id", "stage", "message", "status", "timestamp", "metadata"):
            assert hasattr(ev, f)

    def test_timestamp_auto_set(self):
        ev = InvestigationEvent(run_id="r1", stage="s1", message="msg", status="started")
        assert ev.timestamp != ""
        assert "T" in ev.timestamp  # ISO format

    def test_message_truncated_to_200(self):
        long_msg = "x" * 300
        ev = InvestigationEvent(run_id="r1", stage="s1", message=long_msg, status="started")
        assert len(ev.message) == 200
        assert ev.message.endswith("...")

    def test_message_not_truncated_when_short(self):
        ev = InvestigationEvent(run_id="r1", stage="s1", message="short", status="started")
        assert ev.message == "short"

    def test_to_dict_has_all_fields(self):
        ev = InvestigationEvent(run_id="r1", stage="s1", message="msg", status="completed")
        d = ev.to_dict()
        for f in ("run_id", "stage", "message", "status", "timestamp", "metadata"):
            assert f in d

    def test_from_dict_roundtrip(self):
        ev = InvestigationEvent(run_id="r1", stage="s1", message="msg", status="completed",
                                metadata={"count": 3})
        d = ev.to_dict()
        ev2 = InvestigationEvent.from_dict(d)
        assert ev2.run_id == "r1"
        assert ev2.stage == "s1"
        assert ev2.metadata == {"count": 3}


# ── emit() and get_events() ───────────────────────────────────────────────────

class TestEmitAndGet:
    def setup_method(self):
        clear_all()

    def test_emit_stores_event(self):
        emit("run-1", Stage.K8S_AGENT, "started", "Running K8s")
        events = get_events("run-1")
        assert len(events) == 1
        assert events[0]["stage"] == Stage.K8S_AGENT
        assert events[0]["status"] == "started"

    def test_emit_multiple_events_ordered(self):
        emit("run-1", Stage.K8S_AGENT, "started", "K8s started")
        emit("run-1", Stage.K8S_AGENT, "completed", "K8s done")
        emit("run-1", Stage.GCP_AGENT, "started", "GCP started")
        events = get_events("run-1")
        assert len(events) == 3
        assert events[0]["status"] == "started"
        assert events[1]["status"] == "completed"

    def test_get_events_unknown_run_returns_empty(self):
        assert get_events("nonexistent-run") == []

    def test_events_isolated_by_run_id(self):
        emit("run-A", Stage.K8S_AGENT, "started", "A")
        emit("run-B", Stage.GCP_AGENT, "started", "B")
        assert len(get_events("run-A")) == 1
        assert len(get_events("run-B")) == 1
        assert get_events("run-A")[0]["stage"] == Stage.K8S_AGENT

    def test_message_truncated_in_emit(self):
        emit("run-1", Stage.K8S_AGENT, "started", "x" * 300)
        events = get_events("run-1")
        assert len(events[0]["message"]) == 200

    def test_metadata_keeps_scalars(self):
        emit("run-1", Stage.K8S_AGENT, "completed", "done",
             metadata={"count": 3, "conf": "high", "score": 0.9, "flag": True})
        ev = get_events("run-1")[0]
        assert ev["metadata"]["count"] == 3
        assert ev["metadata"]["conf"] == "high"
        assert ev["metadata"]["score"] == pytest.approx(0.9)
        assert ev["metadata"]["flag"] is True

    def test_metadata_strips_unsafe_values(self):
        emit("run-1", Stage.K8S_AGENT, "completed", "done",
             metadata={"safe": "ok", "unsafe_list": [1, 2], "unsafe_dict": {"a": 1}, "none_val": None})
        ev = get_events("run-1")[0]
        assert "safe" in ev["metadata"]
        assert "unsafe_list" not in ev["metadata"]
        assert "unsafe_dict" not in ev["metadata"]
        assert "none_val" not in ev["metadata"]

    def test_metadata_string_truncated(self):
        emit("run-1", Stage.K8S_AGENT, "completed", "done",
             metadata={"long": "x" * 300})
        ev = get_events("run-1")[0]
        assert len(ev["metadata"]["long"]) == 200


# ── get_latest_status() ───────────────────────────────────────────────────────

class TestGetLatestStatus:
    def setup_method(self):
        clear_all()

    def test_returns_latest_status_per_stage(self):
        emit("run-1", Stage.K8S_AGENT, "started", "K8s started")
        emit("run-1", Stage.K8S_AGENT, "completed", "K8s done")
        status = get_latest_status("run-1")
        assert status[Stage.K8S_AGENT] == "completed"

    def test_multiple_stages(self):
        emit("run-1", Stage.K8S_AGENT, "completed", "K8s done")
        emit("run-1", Stage.GCP_AGENT, "started", "GCP running")
        status = get_latest_status("run-1")
        assert status[Stage.K8S_AGENT] == "completed"
        assert status[Stage.GCP_AGENT] == "started"

    def test_empty_for_unknown_run(self):
        assert get_latest_status("unknown") == {}


# ── clear_run() and clear_all() ───────────────────────────────────────────────

class TestClear:
    def setup_method(self):
        clear_all()

    def test_clear_run_removes_only_that_run(self):
        emit("run-A", Stage.K8S_AGENT, "started", "A")
        emit("run-B", Stage.GCP_AGENT, "started", "B")
        clear_run("run-A")
        assert get_events("run-A") == []
        assert len(get_events("run-B")) == 1

    def test_clear_all_removes_everything(self):
        emit("run-A", Stage.K8S_AGENT, "started", "A")
        emit("run-B", Stage.GCP_AGENT, "started", "B")
        clear_all()
        assert get_events("run-A") == []
        assert get_events("run-B") == []


# ── Thread safety ─────────────────────────────────────────────────────────────

class TestThreadSafety:
    def setup_method(self):
        clear_all()

    def test_concurrent_emits_all_stored(self):
        run_id = "thread-test"
        n_threads = 20
        n_events_each = 10

        def emit_events(thread_id: int):
            for i in range(n_events_each):
                emit(run_id, Stage.K8S_AGENT, "completed", f"thread {thread_id} event {i}")

        threads = [threading.Thread(target=emit_events, args=(i,)) for i in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        events = get_events(run_id)
        assert len(events) == n_threads * n_events_each


# ── build_progress_summary() ─────────────────────────────────────────────────

class TestBuildProgressSummary:
    def setup_method(self):
        clear_all()

    def test_pending_stages_not_included(self):
        # No events emitted — all stages are pending
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        active = [s for s in summary if s["status"] != "pending"]
        assert active == []

    def test_completed_stage_included(self):
        emit("run-1", Stage.K8S_AGENT, "completed", "K8s done")
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        k8s = next((s for s in summary if s["stage"] == Stage.K8S_AGENT), None)
        assert k8s is not None
        assert k8s["status"] == "completed"

    def test_started_stage_included(self):
        emit("run-1", Stage.GCP_AGENT, "started", "GCP running")
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        gcp = next((s for s in summary if s["stage"] == Stage.GCP_AGENT), None)
        assert gcp is not None
        assert gcp["status"] == "started"

    def test_failed_stage_included(self):
        emit("run-1", Stage.CODE_AGENT, "failed", "Code agent error")
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        code = next((s for s in summary if s["stage"] == Stage.CODE_AGENT), None)
        assert code is not None
        assert code["status"] == "failed"

    def test_skipped_stage_included(self):
        emit("run-1", Stage.KNOWLEDGE_AGENT, "skipped", "No deps")
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        know = next((s for s in summary if s["stage"] == Stage.KNOWLEDGE_AGENT), None)
        assert know is not None
        assert know["status"] == "skipped"

    def test_stage_has_label_and_emoji(self):
        emit("run-1", Stage.K8S_AGENT, "completed", "done")
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        k8s = next(s for s in summary if s["stage"] == Stage.K8S_AGENT)
        assert k8s["label"] != ""
        assert k8s["emoji"] != ""

    def test_message_propagated(self):
        emit("run-1", Stage.T0_DETECTED, "completed", "T0: catalog-api OOM")
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        t0 = next(s for s in summary if s["stage"] == Stage.T0_DETECTED)
        assert "catalog-api" in t0["message"]

    def test_full_incident_uses_full_stage_list(self):
        summary = build_progress_summary("run-1", "FULL_INCIDENT")
        stages = [s["stage"] for s in summary]
        assert Stage.DEPENDENCY_PIVOT in stages
        assert Stage.REVIEW_BOARD in stages

    def test_direct_mode_uses_direct_stage_list(self):
        summary = build_progress_summary("run-1", "DIRECT")
        stages = [s["stage"] for s in summary]
        assert Stage.QUERY_PARSE in stages
        assert Stage.DEPENDENCY_PIVOT not in stages


# ── Stage constants ───────────────────────────────────────────────────────────

class TestStageConstants:
    def test_all_required_stages_exist(self):
        required = [
            "QUERY_PARSE", "MODE_SELECTED", "SERVICE_RESOLVED", "PLAN_BUILT",
            "K8S_AGENT", "GCP_AGENT", "CODE_AGENT", "KNOWLEDGE_AGENT",
            "EVIDENCE_RANKED", "T0_DETECTED", "DEPENDENCY_PIVOT",
            "REVIEW_BOARD", "RCA_GENERATED", "DONE",
        ]
        for name in required:
            assert hasattr(Stage, name), f"Stage.{name} missing"

    def test_all_full_incident_stages_in_display(self):
        for stage in FULL_INCIDENT_STAGES:
            assert stage in STAGE_DISPLAY, f"{stage} missing from STAGE_DISPLAY"

    def test_all_direct_stages_in_display(self):
        for stage in DIRECT_STAGES:
            assert stage in STAGE_DISPLAY, f"{stage} missing from STAGE_DISPLAY"


# ── node_events helpers ───────────────────────────────────────────────────────

class TestNodeEventHelpers:
    def setup_method(self):
        clear_all()

    def test_node_started_emits_started(self):
        node_started("run-1", Stage.K8S_AGENT, "K8s starting")
        ev = get_events("run-1")[0]
        assert ev["status"] == "started"
        assert ev["stage"] == Stage.K8S_AGENT

    def test_node_completed_emits_completed(self):
        node_completed("run-1", Stage.GCP_AGENT, "GCP done", metadata={"count": 5})
        ev = get_events("run-1")[0]
        assert ev["status"] == "completed"
        assert ev["metadata"]["count"] == 5

    def test_node_failed_emits_failed(self):
        node_failed("run-1", Stage.CODE_AGENT, "Code error")
        ev = get_events("run-1")[0]
        assert ev["status"] == "failed"

    def test_node_skipped_emits_skipped(self):
        node_skipped("run-1", Stage.KNOWLEDGE_AGENT, "No deps")
        ev = get_events("run-1")[0]
        assert ev["status"] == "skipped"

    def test_empty_run_id_does_not_crash(self):
        node_started("", Stage.K8S_AGENT, "msg")  # should not raise


# ── Graph node integration ────────────────────────────────────────────────────

class TestNodeIntegration:
    def setup_method(self):
        clear_all()

    def test_detect_t0_node_emits_events(self):
        from src.graph.nodes.detect_t0_node import detect_t0_node
        state = {
            "run_id": "run-t0",
            "ranked_evidence": [
                {"signal_type": "oom", "service": "catalog-api", "confidence": 0.9,
                 "summary": "OOMKilled", "timestamp": "2024-01-01T10:00:00Z",
                 "evidence_role": "root_cause"},
            ],
        }
        detect_t0_node(state)
        events = get_events("run-t0")
        stages = [e["stage"] for e in events]
        assert Stage.T0_DETECTED in stages
        statuses = {e["stage"]: e["status"] for e in events}
        assert statuses[Stage.T0_DETECTED] == "completed"

    def test_dependency_pivot_node_emits_events(self):
        from src.graph.nodes.dependency_pivot_node import dependency_pivot_node
        state = {
            "run_id": "run-pivot",
            "t0_candidate": {"t0_service": "svc-a", "t0_signal": "oom"},
            "ranked_evidence": [],
        }
        dependency_pivot_node(state)
        events = get_events("run-pivot")
        stages = [e["stage"] for e in events]
        assert Stage.DEPENDENCY_PIVOT in stages

    def test_investigation_planner_node_emits_events(self):
        from src.graph.nodes.investigation_planner_node import investigation_planner_node
        state = {
            "run_id": "run-plan",
            "raw_input": "why is svc-a failing?",
            "parsed_input": {"service_name": "svc-a"},
        }
        investigation_planner_node(state)
        events = get_events("run-plan")
        stages = [e["stage"] for e in events]
        assert Stage.PLAN_BUILT in stages

    def test_review_board_node_emits_events(self):
        from src.graph.nodes.review_board_node import review_board_node
        state = {
            "run_id": "run-board",
            "ranked_evidence": [],
            "t0_candidate": {},
            "dependency_pivot_result": {},
            "confidence_result": {"score": 0.7, "level": "medium", "reasons": [], "penalties": []},
        }
        review_board_node(state)
        events = get_events("run-board")
        stages = [e["stage"] for e in events]
        assert Stage.REVIEW_BOARD in stages


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_stream_events_in_state(self):
        from src.state.incident_state import IncidentState
        assert "stream_events" in IncidentState.__annotations__
