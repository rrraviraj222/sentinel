"""
Unit tests for core pipeline components (TODO #15).

Covers:
- Time window parser
- T0 detection (signal classification + bucket detection)
- Evidence normalization (dedup + signal classification)
- Dependency pivot (signal scoring + chain building)
- Intent router (deterministic path only — no LLM calls)
- AgentOutput contract converters
"""
import pytest
from datetime import datetime, timezone, timedelta


# ── Time window parser ────────────────────────────────────────────────────────

class TestTimeWindow:
    def test_minutes(self):
        from src.utils.time_window import time_range_to_minutes
        assert time_range_to_minutes("30m") == 30
        assert time_range_to_minutes("2h") == 120
        assert time_range_to_minutes("1d") == 1440

    def test_fallback(self):
        from src.utils.time_window import time_range_to_minutes
        assert time_range_to_minutes("") == 30
        assert time_range_to_minutes("bad") == 30

    def test_resolve_window_with_incident_time(self):
        from src.utils.time_window import resolve_time_window
        start, end = resolve_time_window("2024-01-15T10:00:00Z", "30m")
        s = datetime.fromisoformat(start.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end.replace("Z", "+00:00"))
        assert (e - s).total_seconds() == 30 * 60

    def test_resolve_window_no_incident_time(self):
        from src.utils.time_window import resolve_time_window
        start, end = resolve_time_window("", "1h")
        s = datetime.fromisoformat(start.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end.replace("Z", "+00:00"))
        assert abs((e - s).total_seconds() - 3600) < 5  # within 5s of now

    def test_parse_incident_window(self):
        from src.core.time_window import parse_incident_window
        w = parse_incident_window("2024-01-15T10:00:00Z", "1h")
        assert w.user_start < w.user_end
        assert w.investigation_start < w.user_start  # lookback applied
        assert w.investigation_end > w.user_end       # cooldown applied

    def test_incident_window_gcp_format(self):
        from src.core.time_window import parse_incident_window
        w = parse_incident_window("2024-06-01T12:00:00Z", "30m")
        assert w.gcp_start().endswith("Z")
        assert w.gcp_end().endswith("Z")


# ── T0 detection ─────────────────────────────────────────────────────────────

class TestT0Detection:
    def _make_event(self, ts: str, service: str, signal: str = "error") -> dict:
        return {
            "timestamp": ts,
            "service": service,
            "severity": "ERROR",
            "message": signal,
            "signal_type": signal,
        }

    def test_classify_oom(self):
        from src.incidents.t0_detector import classify_signal
        assert classify_signal("OOMKilled container") == "oom"
        assert classify_signal("out of memory") == "oom"

    def test_classify_crash(self):
        from src.incidents.t0_detector import classify_signal
        assert classify_signal("CrashLoopBackOff") == "crash"

    def test_classify_timeout(self):
        from src.incidents.t0_detector import classify_signal
        assert classify_signal("deadline exceeded") == "timeout"

    def test_classify_grpc(self):
        from src.incidents.t0_detector import classify_signal
        assert classify_signal("grpc status 14 unavailable") == "grpc_unavailable"

    def test_classify_http_5xx(self):
        from src.incidents.t0_detector import classify_signal
        assert classify_signal("status=500 internal server error") == "http_5xx"

    def test_bucket_events(self):
        from src.incidents.t0_detector import bucket_events, normalize_event
        base = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        raw = [
            {"timestamp": (base + timedelta(seconds=i * 5)).isoformat(), "service": "svc-a", "severity": "ERROR", "message": "error"}
            for i in range(10)
        ]
        events = [normalize_event(r) for r in raw]
        buckets = bucket_events(events, bucket_seconds=30)
        assert len(buckets) >= 1
        assert buckets[0].total_events > 0

    def test_detect_t0_bucket_spike(self):
        from src.incidents.t0_detector import bucket_events, detect_t0_bucket, normalize_event
        base = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        # 2 quiet events, then a spike of 15
        raw = (
            [{"timestamp": (base + timedelta(seconds=i * 5)).isoformat(), "service": "svc", "severity": "ERROR", "message": "err"} for i in range(2)]
            + [{"timestamp": (base + timedelta(seconds=120 + i)).isoformat(), "service": "svc", "severity": "ERROR", "message": "err"} for i in range(15)]
        )
        events = [normalize_event(r) for r in raw]
        buckets = bucket_events(events, bucket_seconds=30)
        t0 = detect_t0_bucket(buckets)
        assert t0 is not None
        assert t0.total_events >= 3

    def test_analyze_t0_no_events(self):
        from src.incidents.t0_detector import analyze_t0
        result = analyze_t0([])
        assert result["t0"] is None
        assert result["confidence"] == 0.0

    def test_analyze_t0_with_oom(self):
        from src.incidents.t0_detector import analyze_t0
        base = datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        raw = [
            {"timestamp": (base + timedelta(seconds=i)).isoformat(), "service": "catalog-api", "severity": "ERROR", "message": "OOMKilled"}
            for i in range(10)
        ]
        result = analyze_t0(raw)
        assert result["t0"] is not None
        assert result["confidence"] > 0.0


# ── Evidence normalization ────────────────────────────────────────────────────

class TestEvidenceNormalization:
    def _make_state(self, evidence: list[dict]) -> dict:
        return {
            "ranked_evidence": evidence,
            "parsed_input": {"service_name": "test-svc"},
        }

    def test_deduplication(self):
        from src.graph.nodes.normalize_evidence import build_dedup_key
        ev1 = {"source": "k8s", "service": "svc", "signal": "oom", "description": "OOMKilled"}
        ev2 = {"source": "k8s", "service": "svc", "signal": "oom", "description": "OOMKilled"}
        assert build_dedup_key(ev1) == build_dedup_key(ev2)

    def test_dedup_different_signals(self):
        from src.graph.nodes.normalize_evidence import build_dedup_key
        ev1 = {"source": "k8s", "service": "svc", "signal": "oom", "description": "OOMKilled"}
        ev2 = {"source": "k8s", "service": "svc", "signal": "restart", "description": "pod restarted"}
        assert build_dedup_key(ev1) != build_dedup_key(ev2)

    def test_classify_root_cause(self):
        from src.graph.nodes.normalize_evidence import classify_evidence_type
        ev = {"signal": "oom", "description": "OOMKilled container", "failure_role": ""}
        assert classify_evidence_type(ev) == "root_cause"

    def test_classify_symptom(self):
        from src.graph.nodes.normalize_evidence import classify_evidence_type
        ev = {"signal": "timeout", "description": "probe failed", "failure_role": ""}
        assert classify_evidence_type(ev) == "symptom"


# ── Dependency pivot ──────────────────────────────────────────────────────────

class TestDependencyPivot:
    def test_signal_score_oom_beats_error(self):
        from src.intelligence.dependency.pivot import _build_service_scores
        evidence = [
            {"service": "svc-a", "signal_type": "oom",       "summary": "OOMKilled", "rank_score": 0.9},
            {"service": "svc-b", "signal_type": "error_log", "summary": "error",     "rank_score": 0.4},
        ]
        scores = _build_service_scores(evidence, [])
        assert scores["svc-a"] > scores["svc-b"]

    def test_signal_score_empty(self):
        from src.intelligence.dependency.pivot import _build_service_scores
        scores = _build_service_scores([], [])
        assert scores == {}

    def test_collect_signals_from_state(self):
        from src.intelligence.dependency.pivot import _build_service_scores
        evidence = [
            {"service": "svc-a", "signal_type": "oom",     "summary": "OOMKilled", "rank_score": 0.9},
            {"service": "svc-b", "signal_type": "latency", "summary": "latency",   "rank_score": 0.4},
        ]
        scores = _build_service_scores(evidence, [])
        assert scores.get("svc-a", 0) > scores.get("svc-b", 0)

    def test_no_pivot_when_no_dep_map(self, monkeypatch):
        from src.intelligence.dependency import pivot as mod
        monkeypatch.setattr(mod, "_load_edges", lambda _: [])
        from src.graph.nodes.dependency_pivot_node import dependency_pivot_node
        state = {
            "t0_candidate": {"t0_service": "svc-a"},
            "ranked_evidence": [{"service": "svc-a", "signal_type": "oom", "summary": "OOM",
                                  "rank_score": 0.9, "confidence": 0.9}],
            "timeline_events": [],
            "parsed_input": {"service_name": "svc-a"},
        }
        result = dependency_pivot_node(state)
        pr = result.get("dependency_pivot_result") or {}
        assert pr.get("pivot_count", 0) == 0


# ── AgentOutput contract ──────────────────────────────────────────────────────

class TestAgentOutputContract:
    def test_from_k8s_finding(self):
        from src.schemas.agent_output import from_k8s_finding
        finding = {
            "issue": "pod OOMKilled",
            "evidence": [{"source": "pods", "service": "svc", "signal": "OOMKilled", "description": "container killed", "severity": "critical"}],
            "restart": 3,
            "suspected_root_cause": "memory limit exceeded",
            "confidence": "high",
        }
        out = from_k8s_finding(finding)
        assert out.agent == "k8s"
        assert out.confidence == "high"
        assert out.suspected_root_cause == "memory limit exceeded"
        assert len(out.evidence) == 1
        assert out.evidence[0].signal_type == "oom"

    def test_from_gcp_finding(self):
        from src.schemas.agent_output import from_gcp_finding
        finding = {
            "issue": "high error rate",
            "evidence": [{"source": "logs", "service": "svc", "signal": "5xx errors", "description": "500 responses"}],
            "metrics": {"error_rate": 0.15},
            "timeline": [],
            "suspected_root_cause": "upstream timeout",
            "confidence": "medium",
        }
        out = from_gcp_finding(finding)
        assert out.agent == "gcp"
        assert out.confidence == "medium"
        assert out.metrics == {"error_rate": 0.15}

    def test_from_code_finding(self):
        from src.schemas.agent_output import from_code_finding
        finding = {
            "issue": "risky deployment",
            "evidence": [{"source": "mr", "service": "svc", "description": "memory limit removed", "timestamp": "2024-01-01T10:00:00Z"}],
            "recent_change": {"mr_id": 42},
            "suspected_root_cause": "config change",
            "confidence": "low",
        }
        out = from_code_finding(finding)
        assert out.agent == "code"
        assert out.evidence[0].signal_type == "deployment"

    def test_from_knowledge_finding(self):
        from src.schemas.agent_output import from_knowledge_finding
        finding = {
            "issue": "upstream dependency failure",
            "evidence": [{"source": "dependency_graph", "service": "catalog-api", "description": "catalog-api is upstream"}],
            "blast_radius": {"affected": ["svc-a"]},
            "suspected_root_cause": "catalog-api OOM",
            "confidence": "high",
        }
        out = from_knowledge_finding(finding)
        assert out.agent == "knowledge"
        assert out.evidence[0].signal_type == "dependency"

    def test_agent_output_called_service_default_none(self):
        from src.schemas.agent_output import AgentOutput
        out = AgentOutput(agent="k8s", issue="test")
        assert out.called_service is None

    def test_evidence_item_confidence_clamped(self):
        from src.schemas.agent_output import EvidenceItem
        with pytest.raises(Exception):
            EvidenceItem(source="k8s", confidence=1.5)  # should fail validation


# ── Intent router (deterministic path) ───────────────────────────────────────

class TestIntentRouterDeterministic:
    """Tests the deterministic parts of the router — no LLM calls."""

    def test_intent_to_route_mapping(self):
        from src.graph.routers.chat_intent_router import _INTENT_TO_ROUTE
        assert _INTENT_TO_ROUTE["direct_k8s"] == "direct_k8s"
        assert _INTENT_TO_ROUTE["direct_gcp"] == "direct_gcp"
        assert _INTENT_TO_ROUTE["investigate"] == "investigate"
        assert _INTENT_TO_ROUTE["unknown"] == "investigate"

    def test_valid_routes_set(self):
        from src.graph.routers.chat_intent_router import VALID_ROUTES
        assert "direct_k8s" in VALID_ROUTES
        assert "investigate" in VALID_ROUTES
        assert "direct_knowledge" in VALID_ROUTES

    def test_apply_entities_writes_to_state(self):
        from src.graph.routers.chat_intent_router import _apply_entities
        state: dict = {}
        _apply_entities(state, {"service_name": "my-svc", "namespace": "production", "time_range": "1h"})
        assert state["service_name"] == "my-svc"
        assert state["resolved_namespace"] == "production"
        assert state["time_range"] == "1h"

    def test_apply_entities_does_not_overwrite(self):
        from src.graph.routers.chat_intent_router import _apply_entities
        state: dict = {"service_name": "existing-svc"}
        _apply_entities(state, {"service_name": "new-svc"})
        assert state["service_name"] == "existing-svc"  # not overwritten
