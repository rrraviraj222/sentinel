"""
Tests for intent_router (TODO step 1).

Covers:
- All 6 InvestigationMode values
- The 6 example queries from the TODO spec
- Deterministic keyword fast-path (no LLM)
- classify_intent() pure function
- route_intent() state side-effects
- InvestigationMode enum values
- RoutedIntent schema
"""
import pytest
from src.schemas.intent import InvestigationMode, RoutedIntent
from src.graph.routers.intent_router import (
    classify_intent,
    route_intent,
    _keyword_classify,
    ROUTE_FULL_INCIDENT,
    ROUTE_K8S_ONLY,
    ROUTE_GCP_ONLY,
    ROUTE_CODE_ONLY,
    ROUTE_KNOWLEDGE_ONLY,
    ROUTE_GENERAL_CHAT,
)


# ── InvestigationMode enum ────────────────────────────────────────────────────

class TestInvestigationMode:
    def test_all_six_modes_exist(self):
        modes = {m.value for m in InvestigationMode}
        assert modes == {
            "FULL_INCIDENT", "K8S_ONLY", "GCP_ONLY",
            "CODE_ONLY", "KNOWLEDGE_ONLY", "GENERAL_CHAT",
        }

    def test_mode_is_string_enum(self):
        assert InvestigationMode.FULL_INCIDENT == "FULL_INCIDENT"
        assert InvestigationMode.K8S_ONLY == "K8S_ONLY"


# ── RoutedIntent schema ───────────────────────────────────────────────────────

class TestRoutedIntent:
    def test_defaults(self):
        r = RoutedIntent()
        assert r.mode == InvestigationMode.FULL_INCIDENT
        assert r.confidence == 0.5
        assert r.service_name is None
        assert r.trace_id is None

    def test_all_fields(self):
        r = RoutedIntent(
            mode=InvestigationMode.GCP_ONLY,
            service_name="catalog-api",
            namespace="production",
            time_window="last 1h",
            trace_id="abc123",
            confidence=0.9,
            reason="trace id present",
        )
        assert r.mode == InvestigationMode.GCP_ONLY
        assert r.service_name == "catalog-api"
        assert r.trace_id == "abc123"

    def test_confidence_clamped(self):
        with pytest.raises(Exception):
            RoutedIntent(confidence=1.5)


# ── Keyword fast-path ─────────────────────────────────────────────────────────

class TestKeywordClassify:
    def test_returns_none_for_unknown(self):
        result = _keyword_classify("hello there")
        assert result is None

    def test_full_incident_why(self):
        result = _keyword_classify("why is schedulering-service failing?")
        assert result is not None
        assert result.mode == InvestigationMode.FULL_INCIDENT

    def test_full_incident_rca(self):
        result = _keyword_classify("run RCA for catalog-api")
        assert result is not None
        assert result.mode == InvestigationMode.FULL_INCIDENT

    def test_full_incident_outage(self):
        result = _keyword_classify("there was an outage last night")
        assert result is not None
        assert result.mode == InvestigationMode.FULL_INCIDENT

    def test_k8s_pods(self):
        result = _keyword_classify("show pods in production")
        assert result is not None
        assert result.mode == InvestigationMode.K8S_ONLY

    def test_k8s_restart(self):
        result = _keyword_classify("pod restarts for inventory-api")
        assert result is not None
        assert result.mode == InvestigationMode.K8S_ONLY

    def test_k8s_oom(self):
        result = _keyword_classify("OOMKilled container in production")
        assert result is not None
        assert result.mode == InvestigationMode.K8S_ONLY

    def test_k8s_deployment(self):
        result = _keyword_classify("check deployment status")
        assert result is not None
        assert result.mode == InvestigationMode.K8S_ONLY

    def test_gcp_trace_id(self):
        result = _keyword_classify("search trace id abc123")
        assert result is not None
        assert result.mode == InvestigationMode.GCP_ONLY

    def test_gcp_traceid_nospace(self):
        result = _keyword_classify("look up traceid xyz789")
        assert result is not None
        assert result.mode == InvestigationMode.GCP_ONLY

    def test_gcp_error_rate(self):
        result = _keyword_classify("show error rate for last hour")
        assert result is not None
        assert result.mode == InvestigationMode.GCP_ONLY

    def test_code_mr(self):
        result = _keyword_classify("check recent MR for inventory-api")
        assert result is not None
        assert result.mode == InvestigationMode.CODE_ONLY

    def test_code_merge_request(self):
        result = _keyword_classify("show merge request diff")
        assert result is not None
        assert result.mode == InvestigationMode.CODE_ONLY

    def test_code_gitlab(self):
        result = _keyword_classify("show gitlab pipeline status")
        assert result is not None
        assert result.mode == InvestigationMode.CODE_ONLY

    def test_knowledge_dependency_map(self):
        result = _keyword_classify("show dependency map for catalog-api")
        assert result is not None
        assert result.mode == InvestigationMode.KNOWLEDGE_ONLY

    def test_knowledge_upstream(self):
        result = _keyword_classify("who are the upstream services of inventory-api?")
        assert result is not None
        assert result.mode == InvestigationMode.KNOWLEDGE_ONLY

    def test_knowledge_blast_radius(self):
        result = _keyword_classify("what is the blast radius of catalog-api?")
        assert result is not None
        assert result.mode == InvestigationMode.KNOWLEDGE_ONLY

    def test_confidence_is_high_for_keyword_match(self):
        result = _keyword_classify("show pods in production")
        assert result is not None
        assert result.confidence >= 0.85


# ── TODO spec examples ────────────────────────────────────────────────────────

class TestTODOExamples:
    """Exact examples from the TODO spec — all use keyword fast-path."""

    def test_why_failing_full_incident(self):
        result = _keyword_classify("why is schedulering-service failing?")
        assert result is not None
        assert result.mode == InvestigationMode.FULL_INCIDENT

    def test_show_pods_k8s_only(self):
        result = _keyword_classify("show pods in production")
        assert result is not None
        assert result.mode == InvestigationMode.K8S_ONLY

    def test_search_trace_gcp_only(self):
        result = _keyword_classify("search trace id abc123")
        assert result is not None
        assert result.mode == InvestigationMode.GCP_ONLY

    def test_check_mr_code_only(self):
        result = _keyword_classify("check recent MR for inventory-api")
        assert result is not None
        assert result.mode == InvestigationMode.CODE_ONLY

    def test_dependency_map_knowledge_only(self):
        result = _keyword_classify("show dependency map for catalog-api")
        assert result is not None
        assert result.mode == InvestigationMode.KNOWLEDGE_ONLY


# ── classify_intent() pure function ──────────────────────────────────────────

class TestClassifyIntent:
    def test_returns_routed_intent(self):
        result = classify_intent("show pods in production")
        assert isinstance(result, RoutedIntent)
        assert result.mode == InvestigationMode.K8S_ONLY

    def test_empty_string_does_not_crash(self):
        # Empty string falls through to LLM which may fail — should still return RoutedIntent
        # We monkeypatch the LLM to avoid network calls
        from unittest.mock import patch
        from src.graph.routers import intent_router as mod
        with patch.object(mod, "_llm_classify", return_value=RoutedIntent(
            mode=InvestigationMode.GENERAL_CHAT, confidence=0.3, reason="empty"
        )):
            result = classify_intent("")
            assert isinstance(result, RoutedIntent)


# ── route_intent() state side-effects ────────────────────────────────────────

class TestRouteIntent:
    def test_writes_investigation_mode_to_state(self):
        state = {"raw_input": "show pods in production"}
        route = route_intent(state)
        assert route == ROUTE_K8S_ONLY
        assert state.get("investigation_mode") == InvestigationMode.K8S_ONLY.value

    def test_full_incident_route(self):
        state = {"raw_input": "why is schedulering-service failing?"}
        route = route_intent(state)
        assert route == ROUTE_FULL_INCIDENT

    def test_gcp_route(self):
        state = {"raw_input": "search trace id abc123"}
        route = route_intent(state)
        assert route == ROUTE_GCP_ONLY

    def test_code_route(self):
        state = {"raw_input": "check recent MR for inventory-api"}
        route = route_intent(state)
        assert route == ROUTE_CODE_ONLY

    def test_knowledge_route(self):
        state = {"raw_input": "show dependency map for catalog-api"}
        route = route_intent(state)
        assert route == ROUTE_KNOWLEDGE_ONLY

    def test_empty_input_returns_general_chat(self):
        state = {"raw_input": ""}
        route = route_intent(state)
        assert route == ROUTE_GENERAL_CHAT

    def test_route_constants_are_strings(self):
        assert isinstance(ROUTE_FULL_INCIDENT, str)
        assert isinstance(ROUTE_K8S_ONLY, str)
        assert isinstance(ROUTE_GCP_ONLY, str)
        assert isinstance(ROUTE_CODE_ONLY, str)
        assert isinstance(ROUTE_KNOWLEDGE_ONLY, str)
        assert isinstance(ROUTE_GENERAL_CHAT, str)
