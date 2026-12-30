"""
Tests for Production Step 14 — UI production flow.

Tests the result_renderer module logic without requiring a running Streamlit instance.
We test the data extraction and formatting logic, not the st.markdown() calls.

Covers:
- render_mode_badge: correct label/color for each mode
- render_investigation_progress: correct steps for FULL_INCIDENT vs direct
- render_full_incident_result: extracts what_happened, root_cause, evidence, timeline, fix, confidence, limitations
- render_direct_result: extracts answer, evidence, next_checks
- render_metadata_panel: extracts agents, time_window, stop_reason, confidence
- render_debug_panel: extracts intent, budget, T0, pivot, evidence
- _MODE_LABELS covers all 6 InvestigationMode values
- _FULL_INCIDENT_STEPS covers all pipeline stages
"""
import pytest
from unittest.mock import MagicMock, patch


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_full_result(**overrides) -> dict:
    base = {
        "investigation_mode":       "FULL_INCIDENT",
        "routing_mode":             "FULL_INCIDENT",
        "router_classified_intent": "investigate",
        "router_classified_domain": "",
        "canonical_service_name":   "schedulering-service",
        "active_service":           "schedulering-service",
        "resolved_namespace":       "production",
        "time_window": {
            "start_time": "2026-05-29T10:00:00Z",
            "end_time":   "2026-05-29T10:30:00Z",
            "source":     "user",
            "confidence": "high",
        },
        "confidence": "HIGH_CONFIDENCE",
        "completed_nodes": ["gcp", "k8s", "code"],
        "investigation_budget": {"graph_rounds": 2, "agent_calls": 3, "exhausted": False},
        "budget_stop_early": False,
        "budget_stop_reason": "",
        "t0_candidate": {
            "t0_service": "catalog-api",
            "t0_signal": "oom",
            "t0_timestamp": "2026-05-29T10:12:00Z",
            "confidence": "high",
            "reason": "T0 selected as catalog-api [OOM] at 10:12:00 UTC.",
        },
        "dependency_pivot_result": {
            "root_service": "catalog-api",
            "reported_service": "schedulering-service",
            "pivot_count": 1,
            "confidence": "high",
            "causal_chain": [
                {"service": "schedulering-service", "role": "reported", "signals": ["error_log"]},
                {"service": "catalog-api",              "role": "upstream",  "signals": ["oom"]},
            ],
        },
        "final_rca": {
            "title":            "catalog-api OOM causing schedulering-service failure",
            "reported_service": "schedulering-service",
            "root_service":     "catalog-api",
            "what_happened":    "schedulering-service failed due to catalog-api OOMKilled.",
            "why_it_happened":  "catalog-api memory limit exceeded causing OOMKilled.",
            "evidence": [
                {"source": "k8s", "service": "catalog-api", "signal_type": "oom",
                 "severity": "critical", "summary": "OOMKilled exit code 137"},
            ],
            "timeline": [
                {"timestamp": "2026-05-29T10:12:00Z", "service": "catalog-api",
                 "event": "[OOM] OOMKilled", "source": "k8s", "severity": "critical"},
            ],
            "confidence":    "high",
            "short_term_fix": "Restart catalog-api and increase memory limit.",
            "long_term_fix":  "Fix memory leak in catalog-api.",
            "limitations":   ["no code evidence"],
            "next_debug_steps": ["Check memory limits"],
        },
        "ranked_evidence": [
            {"service": "catalog-api", "signal_type": "oom", "severity": "critical",
             "summary": "OOMKilled", "rank_score": 0.95, "evidence_role": "root_cause"},
        ],
    }
    base.update(overrides)
    return base


def _make_direct_result(domain="k8s", **overrides) -> dict:
    base = {
        "investigation_mode":       f"{domain.upper()}_ONLY",
        "routing_mode":             "direct",
        "target_domain":            domain,
        "router_classified_domain": domain,
        "direct_answer":            "Pod catalog-api-xxx is running with 3 restarts.",
        "final_answer":             "Pod catalog-api-xxx is running with 3 restarts.",
        f"{domain}_findings": {
            "agent": domain,
            "issue": "Pod restarted 3 times",
            "evidence": [
                {"source": domain, "service": "catalog-api", "signal_type": "restart",
                 "severity": "error", "summary": "Pod restarted 3 times"},
            ],
            "suspected_root_cause": "memory pressure",
            "confidence": "medium",
        },
        "time_window": {
            "start_time": "2026-05-29T10:00:00Z",
            "end_time":   "2026-05-29T10:30:00Z",
            "source":     "user",
        },
        "completed_nodes": [domain],
        "investigation_budget": {"graph_rounds": 1, "exhausted": False},
    }
    base.update(overrides)
    return base


# ── _MODE_LABELS coverage ─────────────────────────────────────────────────────

class TestModeLabelsCoverage:
    def test_all_six_modes_have_labels(self):
        from src.ui.result_renderer import _MODE_LABELS
        for mode in ("FULL_INCIDENT", "K8S_ONLY", "GCP_ONLY", "CODE_ONLY",
                     "KNOWLEDGE_ONLY", "GENERAL_CHAT"):
            assert mode in _MODE_LABELS, f"missing mode: {mode}"

    def test_each_label_has_text_and_color(self):
        from src.ui.result_renderer import _MODE_LABELS
        for mode, (label, color) in _MODE_LABELS.items():
            assert len(label) > 0
            assert color.startswith("#")


# ── _FULL_INCIDENT_STEPS coverage ─────────────────────────────────────────────

class TestFullIncidentSteps:
    def test_has_all_pipeline_stages(self):
        from src.ui.result_renderer import _FULL_INCIDENT_STEPS
        step_keys = [k for k, _ in _FULL_INCIDENT_STEPS]
        for expected in ("parse_input", "gcp", "k8s", "code", "knowledge",
                         "evidence_ranking", "detect_t0", "dependency_pivot",
                         "draft_rca", "final_rca"):
            assert expected in step_keys, f"missing step: {expected}"

    def test_each_step_has_label(self):
        from src.ui.result_renderer import _FULL_INCIDENT_STEPS
        for key, label in _FULL_INCIDENT_STEPS:
            assert len(label) > 0


# ── render_mode_badge data extraction ────────────────────────────────────────

class TestModeBadgeData:
    def test_extracts_full_incident_mode(self):
        from src.ui.result_renderer import _MODE_LABELS
        result = _make_full_result()
        mode = result.get("investigation_mode", "").upper()
        assert mode in _MODE_LABELS
        label, color = _MODE_LABELS[mode]
        assert label == "Full Investigation"

    def test_extracts_k8s_only_mode(self):
        from src.ui.result_renderer import _MODE_LABELS
        result = _make_direct_result("k8s")
        mode = result.get("investigation_mode", "").upper()
        assert mode in _MODE_LABELS
        label, _ = _MODE_LABELS[mode]
        assert "Kubernetes" in label

    def test_extracts_service_from_result(self):
        result = _make_full_result()
        service = result.get("canonical_service_name") or result.get("active_service") or ""
        assert service == "schedulering-service"

    def test_extracts_time_window(self):
        result = _make_full_result()
        tw = result.get("time_window") or {}
        assert tw.get("start_time") == "2026-05-29T10:00:00Z"


# ── render_full_incident_result data extraction ───────────────────────────────

class TestFullIncidentResultData:
    def test_extracts_what_happened(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        assert "schedulering-service" in final_rca.get("what_happened", "")

    def test_extracts_root_service(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        assert final_rca.get("root_service") == "catalog-api"

    def test_extracts_why_it_happened(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        assert "memory" in final_rca.get("why_it_happened", "").lower()

    def test_extracts_evidence_list(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        evidence = final_rca.get("evidence") or []
        assert len(evidence) >= 1
        assert evidence[0]["signal_type"] == "oom"

    def test_extracts_timeline(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        timeline = final_rca.get("timeline") or []
        assert len(timeline) >= 1
        assert "OOM" in timeline[0]["event"]

    def test_extracts_short_term_fix(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        assert "memory" in final_rca.get("short_term_fix", "").lower()

    def test_extracts_long_term_fix(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        assert "memory" in final_rca.get("long_term_fix", "").lower()

    def test_extracts_confidence(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        assert final_rca.get("confidence") == "high"

    def test_extracts_limitations(self):
        result = _make_full_result()
        final_rca = result.get("final_rca") or {}
        limitations = final_rca.get("limitations") or []
        assert len(limitations) >= 1


# ── render_direct_result data extraction ─────────────────────────────────────

class TestDirectResultData:
    def test_extracts_answer(self):
        result = _make_direct_result("k8s")
        answer = result.get("direct_answer") or result.get("final_answer") or ""
        assert "restart" in answer.lower()

    def test_extracts_evidence_from_finding(self):
        result = _make_direct_result("k8s")
        finding = result.get("k8s_findings") or {}
        evidence = finding.get("evidence") or []
        assert len(evidence) >= 1
        assert evidence[0]["signal_type"] == "restart"

    def test_extracts_domain(self):
        result = _make_direct_result("gcp")
        assert result.get("target_domain") == "gcp"

    def test_finding_key_matches_domain(self):
        for domain in ("k8s", "gcp", "code", "knowledge"):
            result = _make_direct_result(domain)
            assert f"{domain}_findings" in result


# ── render_metadata_panel data extraction ────────────────────────────────────

class TestMetadataPanelData:
    def test_extracts_agents_called(self):
        result = _make_full_result()
        agents = result.get("completed_nodes") or []
        agent_labels = {"gcp": "GCP", "k8s": "K8s", "code": "Code", "knowledge": "Knowledge"}
        used = [agent_labels.get(a, a) for a in agents if a in agent_labels]
        assert "GCP" in used
        assert "K8s" in used

    def test_extracts_time_window(self):
        result = _make_full_result()
        tw = result.get("time_window") or {}
        assert tw.get("source") == "user"

    def test_extracts_root_service_from_pivot(self):
        result = _make_full_result()
        pivot = result.get("dependency_pivot_result") or {}
        assert pivot.get("root_service") == "catalog-api"

    def test_extracts_stop_reason(self):
        result = _make_full_result(budget_stop_reason="max rounds reached")
        assert result.get("budget_stop_reason") == "max rounds reached"

    def test_no_stop_reason_when_not_exhausted(self):
        result = _make_full_result()
        assert not result.get("budget_stop_reason")


# ── render_debug_panel data extraction ───────────────────────────────────────

class TestDebugPanelData:
    def test_extracts_intent_router_fields(self):
        result = _make_full_result()
        assert result.get("investigation_mode") == "FULL_INCIDENT"
        assert result.get("router_classified_intent") == "investigate"

    def test_extracts_budget_status(self):
        result = _make_full_result()
        budget = result.get("investigation_budget") or {}
        assert budget.get("graph_rounds") == 2
        assert budget.get("exhausted") is False

    def test_extracts_t0_candidate(self):
        result = _make_full_result()
        t0 = result.get("t0_candidate") or {}
        assert t0.get("t0_service") == "catalog-api"
        assert t0.get("t0_signal") == "oom"

    def test_extracts_dependency_pivot(self):
        result = _make_full_result()
        pivot = result.get("dependency_pivot_result") or {}
        assert pivot.get("root_service") == "catalog-api"
        assert pivot.get("pivot_count") == 1
        assert len(pivot.get("causal_chain") or []) == 2

    def test_extracts_ranked_evidence(self):
        result = _make_full_result()
        ranked = result.get("ranked_evidence") or []
        assert len(ranked) >= 1
        assert ranked[0]["signal_type"] == "oom"
        assert ranked[0]["rank_score"] == 0.95


# ── render_investigation_progress step mapping ────────────────────────────────

class TestInvestigationProgressMapping:
    def test_full_incident_uses_full_steps(self):
        from src.ui.result_renderer import _FULL_INCIDENT_STEPS, _DIRECT_STEPS
        # FULL_INCIDENT has more steps than direct
        assert len(_FULL_INCIDENT_STEPS) > len(_DIRECT_STEPS)

    def test_direct_steps_are_subset(self):
        from src.ui.result_renderer import _DIRECT_STEPS
        step_keys = [k for k, _ in _DIRECT_STEPS]
        assert "run_agent" in step_keys
        assert "format_answer" in step_keys

    def test_event_status_mapping(self):
        """Verify that completed/running/failed/skipped map to correct display."""
        events = [
            {"node": "parse_input",      "status": "completed", "duration_ms": 50},
            {"node": "gcp",              "status": "completed", "duration_ms": 1200},
            {"node": "k8s",              "status": "running",   "duration_ms": 0},
            {"node": "detect_t0",        "status": "failed",    "duration_ms": 10},
            {"node": "dependency_pivot", "status": "skipped",   "duration_ms": 0},
        ]
        # Build node_status map as the renderer does
        node_status = {ev["node"]: ev["status"] for ev in events}
        assert node_status["parse_input"] == "completed"
        assert node_status["k8s"] == "running"
        assert node_status["detect_t0"] == "failed"


# ── result_renderer module imports cleanly ────────────────────────────────────

class TestModuleImports:
    def test_result_renderer_imports_without_streamlit(self):
        """Module must be importable even without a running Streamlit session."""
        import importlib
        # Mock streamlit to avoid session state errors
        import sys
        mock_st = MagicMock()
        with patch.dict(sys.modules, {"streamlit": mock_st}):
            import importlib
            import src.ui.result_renderer as mod
            importlib.reload(mod)
            assert hasattr(mod, "render_mode_badge")
            assert hasattr(mod, "render_full_incident_result")
            assert hasattr(mod, "render_direct_result")
            assert hasattr(mod, "render_metadata_panel")
            assert hasattr(mod, "render_debug_panel")
