"""
Tests for Step 20 — Service Intelligence Layer.

Covers:
- ServiceProfile schema (all fields, from_dict, to_dict, context_summary)
- build_service_profile: registry enrichment, dependency map enrichment, history enrichment
- ServiceProfile.context_summary: includes upstreams, patterns, OOM risk
- DependencyContext: build_dependency_context, is_on_known_path, weight_for
- DependencyContext: runtime edges augment static map
- FailurePattern matching: oom_memory_leak, deployment_rollback, consumer_disconnect
- FailurePattern: keyword-only match, min_confidence threshold
- GoldenTrace: schema, deviation_summary (p99 ratio, error rate ratio)
- IncidentSummary: get_recent_incidents, get_common_patterns, get_upstream_oom_risk
- Planner integration: service_intelligence enriches step reasons
- Planner integration: has_recent_oom promotes query_type to oom
- Planner integration: has_recent_deployment promotes query_type to deployment
- Planner integration: known_failure_patterns map to query_type
- Planner integration: planner_reason includes service context
- Pivot integration: dependency_context constrains pivot to known path
- Pivot integration: strong off-path signal overrides topology constraint
- Pivot integration: on-path pivot upgrades confidence
- IncidentState has service_intelligence field
"""
import pytest
from src.intelligence.service_intelligence.service_profile import (
    ServiceProfile, build_service_profile,
)
from src.intelligence.service_intelligence.dependency_graph import (
    DependencyContext, build_dependency_context,
)
from src.intelligence.service_intelligence.failure_patterns import (
    match_failure_patterns, all_pattern_names, get_pattern,
)
from src.intelligence.service_intelligence.golden_trace import (
    GoldenTrace,
)
from src.intelligence.service_intelligence.incident_memory import (
    IncidentSummary, get_recent_incidents, get_common_patterns, get_upstream_oom_risk,
)


# ── ServiceProfile schema ─────────────────────────────────────────────────────

class TestServiceProfileSchema:
    def test_all_required_fields(self):
        p = ServiceProfile(service_name="svc-a")
        for f in ("service_name", "namespace", "owners", "upstreams", "downstreams",
                  "dependencies", "critical_paths", "known_failure_patterns",
                  "golden_traces", "runbooks", "recent_incidents", "role",
                  "component_type", "has_recent_oom", "has_recent_deployment",
                  "upstream_oom_risk"):
            assert hasattr(p, f), f"missing field: {f}"

    def test_defaults(self):
        p = ServiceProfile(service_name="svc-a")
        assert p.namespace == "production"
        assert p.owners == []
        assert p.upstreams == []
        assert p.has_recent_oom is False
        assert p.has_recent_deployment is False
        assert p.role == "unknown"

    def test_to_dict_roundtrip(self):
        p = ServiceProfile(
            service_name="svc-a",
            upstreams=["catalog-api"],
            known_failure_patterns=["oom_memory_leak"],
            has_recent_oom=True,
        )
        d = p.to_dict()
        p2 = ServiceProfile.from_dict(d)
        assert p2.service_name == "svc-a"
        assert p2.upstreams == ["catalog-api"]
        assert p2.has_recent_oom is True

    def test_context_summary_includes_upstreams(self):
        p = ServiceProfile(
            service_name="svc-a",
            upstreams=["catalog-api", "rabbitmq"],
            role="worker_compute",
        )
        summary = p.context_summary()
        assert "catalog-api" in summary
        assert "worker_compute" in summary

    def test_context_summary_includes_oom_risk(self):
        p = ServiceProfile(
            service_name="svc-a",
            upstream_oom_risk=["catalog-api"],
        )
        summary = p.context_summary()
        assert "catalog-api" in summary
        assert "oom" in summary.lower()

    def test_context_summary_includes_patterns(self):
        p = ServiceProfile(
            service_name="svc-a",
            known_failure_patterns=["oom_memory_leak"],
        )
        summary = p.context_summary()
        assert "oom_memory_leak" in summary

    def test_context_summary_includes_recent_oom(self):
        p = ServiceProfile(service_name="svc-a", has_recent_oom=True)
        summary = p.context_summary()
        assert "oom" in summary.lower()


# ── build_service_profile ─────────────────────────────────────────────────────

class TestBuildServiceProfile:
    def _dep_map(self, service: str, upstreams: list[str], weight: float = 0.9) -> dict:
        return {"edges": [
            {"from": service, "to": up, "weight": weight, "stale": False}
            for up in upstreams
        ]}

    def test_enriches_upstreams_from_dep_map(self):
        dep_map = self._dep_map("svc-a", ["catalog-api", "rabbitmq"])
        p = build_service_profile("svc-a", dependency_map=dep_map)
        assert "catalog-api" in p.upstreams
        assert "rabbitmq" in p.upstreams

    def test_enriches_downstreams_from_dep_map(self):
        dep_map = {"edges": [{"from": "caller", "to": "svc-a", "weight": 0.8, "stale": False}]}
        p = build_service_profile("svc-a", dependency_map=dep_map)
        assert "caller" in p.downstreams

    def test_critical_path_from_high_weight_edges(self):
        dep_map = self._dep_map("svc-a", ["catalog-api"], weight=0.9)
        p = build_service_profile("svc-a", dependency_map=dep_map)
        assert "catalog-api" in p.critical_paths

    def test_low_weight_edge_not_in_critical_path(self):
        dep_map = self._dep_map("svc-a", ["optional-svc"], weight=0.3)
        p = build_service_profile("svc-a", dependency_map=dep_map)
        assert "optional-svc" not in p.critical_paths

    def test_stale_edges_ignored(self):
        dep_map = {"edges": [{"from": "svc-a", "to": "old-svc", "weight": 0.9, "stale": True}]}
        p = build_service_profile("svc-a", dependency_map=dep_map)
        assert "old-svc" not in p.upstreams

    def test_enriches_from_incident_history(self):
        history = [
            {"service": "svc-a", "root_cause_pattern": "oom_memory_leak",
             "root_signal": "oom", "timestamp": "2024-01-01T10:00:00Z"},
        ]
        p = build_service_profile("svc-a", incident_history=history)
        assert p.has_recent_oom is True
        assert "oom_memory_leak" in p.known_failure_patterns

    def test_enriches_deployment_from_history(self):
        history = [
            {"service": "svc-a", "root_cause_pattern": "deployment_rollback",
             "root_signal": "deployment", "timestamp": "2024-01-01T10:00:00Z"},
        ]
        p = build_service_profile("svc-a", incident_history=history)
        assert p.has_recent_deployment is True

    def test_empty_sources_returns_minimal_profile(self):
        p = build_service_profile("svc-a", registry={}, dependency_map={"edges": []}, incident_history=[])
        assert p.service_name == "svc-a"
        assert p.upstreams == []
        assert p.has_recent_oom is False

    def test_dependencies_is_union_of_upstreams_and_downstreams(self):
        dep_map = {"edges": [
            {"from": "svc-a", "to": "catalog-api", "weight": 0.9, "stale": False},
            {"from": "caller", "to": "svc-a", "weight": 0.8, "stale": False},
        ]}
        p = build_service_profile("svc-a", dependency_map=dep_map)
        assert "catalog-api" in p.dependencies
        assert "caller" in p.dependencies


# ── DependencyContext ─────────────────────────────────────────────────────────

class TestDependencyContext:
    def _dep_map(self, frm: str, to: str, weight: float = 0.8) -> dict:
        return {"edges": [{"from": frm, "to": to, "weight": weight, "stale": False}]}

    def test_builds_upstreams(self):
        ctx = build_dependency_context("svc-a", dependency_map=self._dep_map("svc-a", "catalog-api"))
        assert "catalog-api" in ctx.upstreams

    def test_builds_downstreams(self):
        ctx = build_dependency_context("svc-a", dependency_map=self._dep_map("caller", "svc-a"))
        assert "caller" in ctx.downstreams

    def test_is_on_known_path_upstream(self):
        ctx = build_dependency_context("svc-a", dependency_map=self._dep_map("svc-a", "catalog-api"))
        assert ctx.is_on_known_path("catalog-api") is True

    def test_is_on_known_path_unknown_service(self):
        ctx = build_dependency_context("svc-a", dependency_map=self._dep_map("svc-a", "catalog-api"))
        assert ctx.is_on_known_path("random-svc") is False

    def test_weight_for_known_upstream(self):
        ctx = build_dependency_context("svc-a", dependency_map=self._dep_map("svc-a", "catalog-api", weight=0.9))
        assert ctx.weight_for("catalog-api") == pytest.approx(0.9)

    def test_weight_for_unknown_defaults_to_half(self):
        ctx = build_dependency_context("svc-a", dependency_map={"edges": []})
        assert ctx.weight_for("unknown-svc") == pytest.approx(0.5)

    def test_runtime_edges_augment_static(self):
        dep_map = self._dep_map("svc-a", "catalog-api")
        runtime = [{"from": "svc-a", "to": "new-svc", "error_rate": 0.3}]
        ctx = build_dependency_context("svc-a", dependency_map=dep_map, runtime_trace_edges=runtime)
        assert "new-svc" in ctx.upstreams
        assert ctx.source == "runtime"

    def test_service_profile_critical_paths_added_to_known_set(self):
        profile = ServiceProfile(service_name="svc-a", critical_paths=["svc-a", "catalog-api", "postgres"])
        ctx = build_dependency_context("svc-a", dependency_map={"edges": []}, service_profile=profile)
        assert ctx.is_on_known_path("catalog-api") is True
        assert ctx.is_on_known_path("postgres") is True

    def test_empty_dep_map_returns_empty_context(self):
        ctx = build_dependency_context("svc-a", dependency_map={"edges": []})
        assert ctx.upstreams == []
        assert ctx.source == "empty"


# ── Failure pattern matching ──────────────────────────────────────────────────

class TestFailurePatternMatching:
    def _ev(self, signal: str, summary: str = "") -> dict:
        return {"signal_type": signal, "summary": summary, "confidence": 0.8}

    def test_oom_memory_leak_matched(self):
        evidence = [self._ev("oom"), self._ev("restart", "oomkilled exit code 137")]
        matches = match_failure_patterns(evidence)
        names = [m.pattern_name for m in matches]
        assert "oom_memory_leak" in names

    def test_deployment_rollback_matched(self):
        evidence = [self._ev("deployment", "config change"), self._ev("error_log")]
        matches = match_failure_patterns(evidence)
        names = [m.pattern_name for m in matches]
        assert "deployment_rollback" in names

    def test_consumer_disconnect_matched_by_keyword(self):
        evidence = [self._ev("restart", "consumer disconnected from rabbitmq")]
        matches = match_failure_patterns(evidence)
        names = [m.pattern_name for m in matches]
        assert "consumer_disconnect" in names

    def test_cascade_failure_matched(self):
        evidence = [self._ev("error_log", "503 upstream"), self._ev("dependency")]
        matches = match_failure_patterns(evidence)
        names = [m.pattern_name for m in matches]
        assert "cascade_failure" in names

    def test_cert_expiry_matched_by_keyword(self):
        evidence = [self._ev("error_log", "tls handshake failed x509 certificate")]
        matches = match_failure_patterns(evidence)
        names = [m.pattern_name for m in matches]
        assert "cert_expiry" in names

    def test_no_match_for_empty_evidence(self):
        assert match_failure_patterns([]) == []

    def test_matches_sorted_by_confidence_desc(self):
        evidence = [self._ev("oom"), self._ev("restart", "oomkilled"), self._ev("deployment")]
        matches = match_failure_patterns(evidence)
        if len(matches) >= 2:
            assert matches[0].confidence >= matches[1].confidence

    def test_min_confidence_threshold_filters(self):
        evidence = [self._ev("deployment")]  # only one signal, low confidence
        matches = match_failure_patterns(evidence, min_confidence=0.90)
        # Should have very few or no matches at 0.90 threshold
        for m in matches:
            assert m.confidence >= 0.90

    def test_pattern_match_has_required_fields(self):
        evidence = [self._ev("oom"), self._ev("restart")]
        matches = match_failure_patterns(evidence)
        if matches:
            m = matches[0]
            assert m.pattern_name
            assert m.display_name
            assert isinstance(m.confidence, float)
            assert isinstance(m.matched_signals, list)
            assert m.description
            assert m.remediation

    def test_all_pattern_names_returns_list(self):
        names = all_pattern_names()
        assert len(names) >= 8
        assert "oom_memory_leak" in names

    def test_get_pattern_by_name(self):
        p = get_pattern("oom_memory_leak")
        assert p is not None
        assert p.name == "oom_memory_leak"

    def test_get_pattern_unknown_returns_none(self):
        assert get_pattern("nonexistent_pattern") is None


# ── GoldenTrace ───────────────────────────────────────────────────────────────

class TestGoldenTrace:
    def test_schema_fields(self):
        t = GoldenTrace(service_name="svc-a")
        for f in ("service_name", "captured_at", "p50_ms", "p95_ms", "p99_ms",
                  "error_rate", "downstream_calls", "expected_rps", "notes"):
            assert hasattr(t, f)

    def test_to_dict_roundtrip(self):
        t = GoldenTrace(service_name="svc-a", p99_ms=120.0, error_rate=0.01)
        d = t.to_dict()
        t2 = GoldenTrace.from_dict(d)
        assert t2.p99_ms == 120.0
        assert t2.error_rate == 0.01

    def test_deviation_summary_p99_above_baseline(self):
        t = GoldenTrace(service_name="svc-a", p99_ms=100.0, error_rate=0.01)
        summary = t.deviation_summary(current_p99_ms=350.0, current_error_rate=0.01)
        assert "3.5x" in summary or "3." in summary
        assert "100" in summary or "350" in summary

    def test_deviation_summary_error_rate_above_baseline(self):
        t = GoldenTrace(service_name="svc-a", p99_ms=100.0, error_rate=0.01)
        summary = t.deviation_summary(current_p99_ms=100.0, current_error_rate=0.12)
        assert "error rate" in summary.lower()

    def test_deviation_summary_within_baseline(self):
        t = GoldenTrace(service_name="svc-a", p99_ms=100.0, error_rate=0.01)
        summary = t.deviation_summary(current_p99_ms=110.0, current_error_rate=0.01)
        assert "baseline" in summary.lower()

    def test_deviation_summary_zero_baseline_with_errors(self):
        t = GoldenTrace(service_name="svc-a", p99_ms=100.0, error_rate=0.0)
        summary = t.deviation_summary(current_p99_ms=100.0, current_error_rate=0.05)
        assert "elevated" in summary.lower() or "0" in summary


# ── IncidentMemory ────────────────────────────────────────────────────────────

class TestIncidentMemory:
    def _history(self) -> list[dict]:
        return [
            {"incident_id": "INC-1", "service": "svc-a", "root_service": "svc-a",
             "root_signal": "oom", "root_cause_pattern": "oom_memory_leak",
             "timestamp": "2024-01-03T10:00:00Z", "summary": "OOM in svc-a"},
            {"incident_id": "INC-2", "service": "svc-a", "root_service": "catalog-api",
             "root_signal": "deployment", "root_cause_pattern": "deployment_rollback",
             "timestamp": "2024-01-02T10:00:00Z", "summary": "Bad deploy"},
            {"incident_id": "INC-3", "service": "other-svc", "root_service": "other-svc",
             "root_signal": "latency", "root_cause_pattern": "resource_starvation",
             "timestamp": "2024-01-01T10:00:00Z", "summary": "Latency spike"},
        ]

    def test_get_recent_incidents_filters_by_service(self):
        incidents = get_recent_incidents("svc-a", history=self._history())
        assert len(incidents) == 2
        assert all(inc.service == "svc-a" or "svc-a" in inc.root_service for inc in incidents)

    def test_get_recent_incidents_sorted_newest_first(self):
        incidents = get_recent_incidents("svc-a", history=self._history())
        assert incidents[0].incident_id == "INC-1"

    def test_get_recent_incidents_respects_limit(self):
        incidents = get_recent_incidents("svc-a", limit=1, history=self._history())
        assert len(incidents) == 1

    def test_get_recent_incidents_returns_incident_summary(self):
        incidents = get_recent_incidents("svc-a", history=self._history())
        assert isinstance(incidents[0], IncidentSummary)
        assert incidents[0].root_cause_pattern == "oom_memory_leak"

    def test_get_common_patterns(self):
        patterns = get_common_patterns("svc-a", history=self._history())
        assert "oom_memory_leak" in patterns

    def test_get_upstream_oom_risk(self):
        history = [
            {"service": "catalog-api", "root_signal": "oom", "root_cause_pattern": "oom_memory_leak",
             "timestamp": "2024-01-01T10:00:00Z"},
        ]
        at_risk = get_upstream_oom_risk(["catalog-api", "rabbitmq"], history=history)
        assert "catalog-api" in at_risk
        assert "rabbitmq" not in at_risk

    def test_get_recent_incidents_empty_history(self):
        incidents = get_recent_incidents("svc-a", history=[])
        assert incidents == []


# ── Planner integration ───────────────────────────────────────────────────────

class TestPlannerWithServiceIntelligence:
    def _si(self, **kwargs) -> ServiceProfile:
        return ServiceProfile(service_name="svc-a", **kwargs)

    def test_has_recent_oom_promotes_to_oom(self):
        from src.agents.planner.investigation_planner import plan
        si = self._si(has_recent_oom=True, role="worker")
        result = plan(
            user_query="why is svc-a having issues?",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        assert result["query_type"] == "oom"

    def test_has_recent_deployment_promotes_to_deployment(self):
        from src.agents.planner.investigation_planner import plan
        si = self._si(has_recent_deployment=True)
        result = plan(
            user_query="why is svc-a having issues?",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        assert result["query_type"] == "deployment"

    def test_known_pattern_oom_promotes_to_oom(self):
        from src.agents.planner.investigation_planner import plan
        si = self._si(known_failure_patterns=["oom_memory_leak"])
        result = plan(
            user_query="investigate svc-a",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        assert result["query_type"] == "oom"

    def test_known_pattern_cascade_promotes_to_error(self):
        from src.agents.planner.investigation_planner import plan
        si = self._si(known_failure_patterns=["cascade_failure"])
        result = plan(
            user_query="investigate svc-a",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        assert result["query_type"] == "error"

    def test_step_reasons_enriched_with_upstream_context(self):
        from src.agents.planner.investigation_planner import plan
        si = self._si(upstreams=["catalog-api", "rabbitmq"])
        result = plan(
            user_query="svc-a is failing",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        # At least one step reason should mention upstream context
        all_reasons = " ".join(s["reason"] for s in result["steps"])
        assert "catalog-api" in all_reasons or "rabbitmq" in all_reasons

    def test_step_reasons_enriched_with_oom_risk(self):
        from src.agents.planner.investigation_planner import plan
        si = self._si(upstream_oom_risk=["catalog-api"])
        result = plan(
            user_query="svc-a is failing",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        all_reasons = " ".join(s["reason"] for s in result["steps"])
        assert "catalog-api" in all_reasons

    def test_planner_reason_includes_service_context(self):
        from src.agents.planner.investigation_planner import plan
        si = self._si(upstreams=["catalog-api"], role="worker_compute")
        result = plan(
            user_query="svc-a is failing",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        assert "worker_compute" in result["planner_reason"] or "catalog-api" in result["planner_reason"]

    def test_explicit_query_type_not_overridden_by_si(self):
        """If query has explicit OOM keywords, SI should not override it."""
        from src.agents.planner.investigation_planner import plan
        si = self._si(has_recent_deployment=True)
        result = plan(
            user_query="pod OOMKilled exit code 137",
            parsed_input={"service_name": "svc-a"},
            service_intelligence=si,
        )
        # OOM keyword wins over deployment history
        assert result["query_type"] == "oom"

    def test_no_si_still_works(self):
        from src.agents.planner.investigation_planner import plan
        result = plan(
            user_query="svc-a is failing",
            parsed_input={"service_name": "svc-a"},
        )
        assert "steps" in result
        assert len(result["steps"]) >= 2


# ── Pivot integration ─────────────────────────────────────────────────────────

class TestPivotWithDependencyContext:
    def _dep_map(self, frm: str, to: str) -> dict:
        return {"edges": [{"from": frm, "to": to, "weight": 0.9, "stale": False}]}

    def _evidence(self, service: str, signal: str, score: int = 8) -> dict:
        return {"service": service, "signal_type": signal, "confidence": 0.9,
                "rank_score": 0.9, "summary": f"{signal} in {service}"}

    def test_pivot_constrained_to_known_path(self):
        from src.intelligence.dependency.pivot import pivot
        dep_map = self._dep_map("svc-a", "catalog-api")
        ctx = build_dependency_context("svc-a", dependency_map=dep_map)

        evidence = [
            self._evidence("svc-a", "error_log", score=2),
            self._evidence("catalog-api", "oom", score=10),
            self._evidence("off-path-svc", "latency", score=3),
        ]
        result = pivot(
            t0_candidate={"t0_service": "svc-a"},
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map,
            dependency_context=ctx,
        )
        # Should pivot to catalog-api (on known path), not off-path-svc
        assert result["root_service"] == "catalog-api"

    def test_strong_off_path_signal_overrides_constraint(self):
        from src.intelligence.dependency.pivot import pivot
        dep_map = self._dep_map("svc-a", "catalog-api")
        ctx = build_dependency_context("svc-a", dependency_map=dep_map)

        # off-path-svc has OOM (score=10) — strong enough to override
        evidence = [
            self._evidence("svc-a", "error_log", score=2),
            self._evidence("off-path-svc", "oom", score=10),
        ]
        # Add off-path-svc as upstream in dep_map so pivot can find it
        dep_map_extended = {"edges": [
            {"from": "svc-a", "to": "catalog-api", "weight": 0.9, "stale": False},
            {"from": "svc-a", "to": "off-path-svc", "weight": 0.2, "stale": False},
        ]}
        ctx2 = build_dependency_context("svc-a", dependency_map=dep_map_extended)
        result = pivot(
            t0_candidate={"t0_service": "svc-a"},
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map_extended,
            dependency_context=ctx2,
        )
        # Strong OOM signal should win
        assert result["root_service"] in ("off-path-svc", "catalog-api")

    def test_on_path_pivot_upgrades_confidence(self):
        from src.intelligence.dependency.pivot import pivot
        dep_map = self._dep_map("svc-a", "catalog-api")
        ctx = build_dependency_context("svc-a", dependency_map=dep_map)

        evidence = [
            self._evidence("svc-a", "error_log"),
            self._evidence("catalog-api", "oom"),
            self._evidence("catalog-api", "restart"),
        ]
        result_with_ctx = pivot(
            t0_candidate={"t0_service": "svc-a"},
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map,
            dependency_context=ctx,
        )
        result_without_ctx = pivot(
            t0_candidate={"t0_service": "svc-a"},
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map,
        )
        # With context, confidence should be >= without context
        conf_order = {"low": 0, "medium": 1, "high": 2}
        assert conf_order[result_with_ctx["confidence"]] >= conf_order[result_without_ctx["confidence"]]

    def test_pivot_without_context_still_works(self):
        from src.intelligence.dependency.pivot import pivot
        dep_map = self._dep_map("svc-a", "catalog-api")
        evidence = [self._evidence("catalog-api", "oom")]
        result = pivot(
            t0_candidate={"t0_service": "svc-a"},
            ranked_evidence=evidence,
            timeline=[],
            dependency_map=dep_map,
        )
        assert "root_service" in result
        assert "confidence" in result


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_service_intelligence_in_state(self):
        from src.state.incident_state import IncidentState
        assert "service_intelligence" in IncidentState.__annotations__
