"""
Tests for Production Step 11 — observability + audit logging.

Covers:
- RunObserver: run-level fields, agent-level, tool-level, RCA-level
- RunObserver.set_from_state() populates all run fields from state
- RunObserver.record_rca_from_state() populates RCA fields from state
- RunObserver context manager flushes on exit
- RunObserver.close() writes to runs.jsonl
- log_run() one-shot convenience function
- No raw secrets/tokens/full logs in output
- _trunc() truncates long strings
- _safe_chain() strips raw log fields from causal chain
- record_agent_event() / record_tool_event() use active observer
- set_active_observer() / get_active_observer()
- observe_agent() context manager records timing
- graph_run_logger.log_graph_run() delegates to observability
- run_id field in IncidentState
"""
import json
import pytest
from pathlib import Path
from datetime import datetime, timezone


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_state(**overrides) -> dict:
    base = {
        "investigation_id":        "run-abc123",
        "user_id":                 "user-1",
        "raw_input":               "why is catalog-api failing?",
        "router_classified_intent": "investigate",
        "routing_mode":            "FULL_INCIDENT",
        "canonical_service_name":  "catalog-api",
        "resolved_namespace":      "production",
        "time_window": {
            "start_time": "2026-05-29T10:00:00Z",
            "end_time":   "2026-05-29T10:30:00Z",
            "source":     "user",
            "confidence": "high",
        },
        "confidence":              "HIGH_CONFIDENCE",
        "completed_nodes":         ["k8s", "gcp", "code"],
        "investigation_rounds":    2,
        "ranked_evidence":         [{"signal_type": "oom"}] * 5,
        "investigation_budget":    {"exhausted": False},
        "t0_candidate": {
            "t0_service":   "catalog-api",
            "t0_timestamp": "2026-05-29T10:12:00Z",
            "confidence":   "high",
        },
        "dependency_pivot_result": {
            "root_service":  "catalog-api",
            "causal_chain":  [
                {"service": "schedulering-service", "role": "reported", "signals": ["error_log"]},
                {"service": "catalog-api",              "role": "upstream",  "signals": ["oom"]},
            ],
        },
        "final_rca": {
            "reported_service": "schedulering-service",
            "root_service":     "catalog-api",
            "confidence":       "high",
            "limitations":      ["no code evidence"],
        },
    }
    base.update(overrides)
    return base


# ── RunObserver: run-level ────────────────────────────────────────────────────

class TestRunObserverRunLevel:
    def test_run_id_auto_generated(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        assert len(obs.run_id) > 0

    def test_run_id_from_constructor(self):
        from src.core.observability import RunObserver
        obs = RunObserver(run_id="test-123")
        assert obs.run_id == "test-123"

    def test_set_run_field(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.set_run_field("service", "catalog-api")
        assert obs._run["service"] == "catalog-api"

    def test_set_from_state_populates_all_fields(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.set_from_state(_make_state())
        assert obs._run["service"] == "catalog-api"
        assert obs._run["namespace"] == "production"
        assert obs._run["detected_intent"] == "investigate"
        assert obs._run["selected_mode"] == "FULL_INCIDENT"
        assert obs._run["final_confidence"] == "HIGH_CONFIDENCE"
        assert obs._run["evidence_count"] == 5

    def test_set_from_state_time_window(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.set_from_state(_make_state())
        tw = obs._run["time_window"]
        assert tw["start_time"] == "2026-05-29T10:00:00Z"
        assert tw["source"] == "user"

    def test_set_from_state_never_raises(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.set_from_state(None)   # should not raise
        obs.set_from_state({})     # should not raise


# ── RunObserver: agent-level ──────────────────────────────────────────────────

class TestRunObserverAgentLevel:
    def test_record_agent_appends(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_agent("k8s", latency_ms=120, evidence_count=3, confidence="high")
        assert len(obs._agents) == 1
        assert obs._agents[0]["agent_name"] == "k8s"

    def test_record_agent_all_fields(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_agent(
            agent_name="gcp",
            latency_ms=250.5,
            tools_called=["search_gcp_logs"],
            evidence_count=7,
            confidence="medium",
            suspected_root_cause="catalog-api OOM",
        )
        a = obs._agents[0]
        assert a["latency_ms"] == 250.5
        assert a["tools_called"] == ["search_gcp_logs"]
        assert a["evidence_count"] == 7
        assert a["suspected_root_cause"] == "catalog-api OOM"

    def test_multiple_agents_recorded(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_agent("k8s")
        obs.record_agent("gcp")
        obs.record_agent("code")
        assert len(obs._agents) == 3


# ── RunObserver: tool-level ───────────────────────────────────────────────────

class TestRunObserverToolLevel:
    def test_record_tool_allowed(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_tool("get_pods", allowed=True, latency_ms=45)
        assert len(obs._tools) == 1
        assert obs._tools[0]["allowed"] is True

    def test_record_tool_blocked(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_tool("delete_pod", allowed=False, error="blocked pattern 'delete'")
        assert obs._tools[0]["allowed"] is False
        assert "delete" in obs._tools[0]["error"]

    def test_record_tool_no_raw_payload(self):
        """Tool records must not contain raw log payloads."""
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_tool(
            "get_pod_logs",
            allowed=True,
            input_summary="pod=catalog-api-xxx",
            output_summary="100 log lines returned",  # summary only, not raw logs
        )
        t = obs._tools[0]
        assert "100 log lines" in t["output_summary"]
        assert len(t["output_summary"]) <= 500


# ── RunObserver: RCA-level ────────────────────────────────────────────────────

class TestRunObserverRCALevel:
    def test_record_rca_fields(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_rca(
            reported_service="schedulering-service",
            root_service="catalog-api",
            t0_service="catalog-api",
            t0_timestamp="2026-05-29T10:12:00Z",
            causal_chain=[
                {"service": "schedulering-service", "role": "reported", "signals": ["error_log"]},
                {"service": "catalog-api",              "role": "upstream",  "signals": ["oom"]},
            ],
            limitations=["no code evidence"],
            confidence="high",
        )
        r = obs._rca
        assert r["reported_service"] == "schedulering-service"
        assert r["root_service"] == "catalog-api"
        assert r["t0_service"] == "catalog-api"
        assert len(r["causal_chain"]) == 2
        assert r["limitations"] == ["no code evidence"]

    def test_record_rca_from_state(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_rca_from_state(_make_state())
        assert obs._rca["root_service"] == "catalog-api"
        assert obs._rca["t0_service"] == "catalog-api"
        assert obs._rca["t0_timestamp"] == "2026-05-29T10:12:00Z"

    def test_record_rca_from_state_never_raises(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_rca_from_state(None)
        obs.record_rca_from_state({})


# ── RunObserver: file output ──────────────────────────────────────────────────

class TestRunObserverFileOutput:
    def test_close_writes_to_file(self, tmp_path, monkeypatch):
        from src.core import observability as mod
        monkeypatch.setattr(mod, "_LOG_PATH", tmp_path / "runs.jsonl")

        obs = mod.RunObserver(run_id="test-run", query="test query")
        obs.set_run_field("service", "catalog-api")
        obs.record_agent("k8s", latency_ms=100)
        obs.record_tool("get_pods", allowed=True)
        obs.close()

        log_file = tmp_path / "runs.jsonl"
        assert log_file.exists()
        record = json.loads(log_file.read_text().strip())
        assert record["run_id"] == "test-run"
        assert record["service"] == "catalog-api"
        assert len(record["agents"]) == 1
        assert len(record["tools"]) == 1

    def test_close_never_raises_on_bad_path(self, monkeypatch):
        from src.core import observability as mod
        monkeypatch.setattr(mod, "_LOG_PATH", Path("/nonexistent/path/runs.jsonl"))
        obs = mod.RunObserver()
        obs.close()  # must not raise

    def test_context_manager_flushes_on_exit(self, tmp_path, monkeypatch):
        from src.core import observability as mod
        monkeypatch.setattr(mod, "_LOG_PATH", tmp_path / "runs.jsonl")

        with mod.RunObserver(run_id="ctx-test") as obs:
            obs.set_run_field("service", "svc-a")

        log_file = tmp_path / "runs.jsonl"
        assert log_file.exists()
        record = json.loads(log_file.read_text().strip())
        assert record["run_id"] == "ctx-test"
        assert record["total_latency_ms"] >= 0

    def test_record_has_all_required_run_fields(self, tmp_path, monkeypatch):
        from src.core import observability as mod
        monkeypatch.setattr(mod, "_LOG_PATH", tmp_path / "runs.jsonl")

        with mod.RunObserver(run_id="field-test", query="test") as obs:
            obs.set_from_state(_make_state())
            obs.record_rca_from_state(_make_state())

        record = json.loads((tmp_path / "runs.jsonl").read_text().strip())
        for field in ("run_id", "user_query", "detected_intent", "selected_mode",
                      "service", "namespace", "time_window", "start_time", "end_time",
                      "total_latency_ms", "final_confidence", "stop_reason",
                      "agents", "tools", "rca"):
            assert field in record, f"missing field: {field}"


# ── No secrets in output ──────────────────────────────────────────────────────

class TestNoSecretsInOutput:
    def test_trunc_truncates_long_strings(self):
        from src.core.observability import _trunc
        long = "x" * 1000
        result = _trunc(long)
        assert len(result) <= 500

    def test_trunc_handles_none(self):
        from src.core.observability import _trunc
        assert _trunc(None) == ""

    def test_safe_chain_strips_raw_logs(self):
        from src.core.observability import _safe_chain
        chain = [
            {"service": "svc-a", "role": "reported", "signals": ["oom"],
             "current_logs": "HUGE LOG DUMP " * 100,  # must be stripped
             "summary": "OOMKilled"},
        ]
        result = _safe_chain(chain)
        assert len(result) == 1
        assert "current_logs" not in result[0]
        assert result[0]["service"] == "svc-a"

    def test_safe_chain_caps_at_5(self):
        from src.core.observability import _safe_chain
        chain = [{"service": f"svc-{i}", "role": "upstream", "signals": []} for i in range(10)]
        result = _safe_chain(chain)
        assert len(result) <= 5

    def test_agent_suspected_rc_truncated(self):
        from src.core.observability import RunObserver
        obs = RunObserver()
        obs.record_agent("k8s", suspected_root_cause="x" * 1000)
        assert len(obs._agents[0]["suspected_root_cause"]) <= 500


# ── Active observer ───────────────────────────────────────────────────────────

class TestActiveObserver:
    def test_set_and_get_active_observer(self):
        from src.core.observability import RunObserver, set_active_observer, get_active_observer
        obs = RunObserver()
        set_active_observer(obs)
        assert get_active_observer() is obs
        set_active_observer(None)
        assert get_active_observer() is None

    def test_record_agent_event_uses_active_observer(self):
        from src.core.observability import (
            RunObserver, set_active_observer, record_agent_event
        )
        obs = RunObserver()
        set_active_observer(obs)
        record_agent_event("k8s", latency_ms=100, evidence_count=3)
        set_active_observer(None)
        assert len(obs._agents) == 1
        assert obs._agents[0]["agent_name"] == "k8s"

    def test_record_tool_event_uses_active_observer(self):
        from src.core.observability import (
            RunObserver, set_active_observer, record_tool_event
        )
        obs = RunObserver()
        set_active_observer(obs)
        record_tool_event("get_pods", allowed=True, latency_ms=45)
        set_active_observer(None)
        assert len(obs._tools) == 1

    def test_record_event_no_op_when_no_observer(self):
        from src.core.observability import set_active_observer, record_agent_event
        set_active_observer(None)
        record_agent_event("k8s")  # must not raise


# ── observe_agent context manager ────────────────────────────────────────────

class TestObserveAgent:
    def test_observe_agent_records_timing(self):
        from src.core.observability import RunObserver, observe_agent
        obs = RunObserver()
        with observe_agent("k8s", observer=obs) as ctx:
            ctx.evidence_count = 5
            ctx.confidence = "high"
        assert len(obs._agents) == 1
        assert obs._agents[0]["evidence_count"] == 5
        assert obs._agents[0]["latency_ms"] >= 0

    def test_observe_agent_no_observer_no_crash(self):
        from src.core.observability import observe_agent
        with observe_agent("k8s", observer=None) as ctx:
            ctx.evidence_count = 3  # must not raise


# ── log_run one-shot ──────────────────────────────────────────────────────────

class TestLogRun:
    def test_log_run_writes_file(self, tmp_path, monkeypatch):
        from src.core import observability as mod
        monkeypatch.setattr(mod, "_LOG_PATH", tmp_path / "runs.jsonl")

        mod.log_run(state=_make_state(), duration_s=5.2)

        log_file = tmp_path / "runs.jsonl"
        assert log_file.exists()
        record = json.loads(log_file.read_text().strip())
        assert record["service"] == "catalog-api"
        assert record["total_latency_ms"] >= 0

    def test_log_run_never_raises(self):
        from src.core.observability import log_run
        log_run(state=None, duration_s=0)
        log_run(state={}, duration_s=1.0, error="test error")


# ── graph_run_logger delegation ───────────────────────────────────────────────

class TestGraphRunLoggerDelegation:
    def test_log_graph_run_writes_legacy_file(self, tmp_path, monkeypatch):
        from src.observability import graph_run_logger as mod
        from src.core import observability as obs_mod
        monkeypatch.setattr(mod, "_LOG_PATH", tmp_path / "graph_runs.jsonl")
        monkeypatch.setattr(obs_mod, "_LOG_PATH", tmp_path / "runs.jsonl")

        mod.log_graph_run(state=_make_state(), duration_s=3.0)

        assert (tmp_path / "graph_runs.jsonl").exists()

    def test_log_graph_run_never_raises(self):
        from src.observability.graph_run_logger import log_graph_run
        log_graph_run(state=None, duration_s=0)
        log_graph_run(state={}, duration_s=1.0, error="test")


# ── run_id in IncidentState ───────────────────────────────────────────────────

class TestRunIdInState:
    def test_run_id_field_exists_in_incident_state(self):
        from src.state.incident_state import IncidentState
        # TypedDict fields are in __annotations__
        assert "run_id" in IncidentState.__annotations__
