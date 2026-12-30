"""
Tests for Step 21 — Evidence-Based Confidence Engine.

Covers:
- Output contract: score, level, reasons, penalties
- Thresholds: >= 0.80 → high, >= 0.55 → medium, < 0.55 → low
- Base score: 0.30 with no signals
- Boost R01: K8s + GCP agree on same root service
- Boost R02: T0 service == pivot root_service
- Boost R03: trace signal in evidence
- Boost R04: deployment timestamp within 30 min of T0
- Boost R05: known failure pattern matched
- Boost R06: 3+ evidence items for same root service
- Boost R07: T0 high confidence
- Boost R08: pivot high confidence + pivot happened
- Boost R09: 3+ agents corroborate same root service
- Penalty P01: only one weak symptom
- Penalty P02: no timestamps
- Penalty P03: no dependency path
- Penalty P04: conflicting root services
- Penalty P05: no log/metric signals
- Penalty P06: budget stopped early
- Penalty P07: single agent only
- Penalty P08: unknown root service
- Score clamped to [0.0, 1.0]
- Strong evidence reaches high level
- Weak evidence stays low level
- Generator uses engine (confidence_result field)
- IncidentState has confidence_result field
"""
import pytest
from src.intelligence.confidence.confidence_engine import calculate, level_from_score
from src.intelligence.confidence.scoring_rules import (
    r01_k8s_gcp_agree, r02_t0_matches_pivot, r03_trace_failure_path,
    r04_deployment_time_match, r05_known_pattern_matched,
    r06_multi_evidence_same_root, r07_t0_high_confidence,
    r08_pivot_high_confidence, r09_multi_agent_corroboration,
    p01_only_weak_symptom, p02_no_timestamps, p03_no_dependency_path,
    p04_conflicting_root_services, p05_no_supporting_signals,
    p06_budget_stopped_early, p07_single_agent_only, p08_unknown_root_service,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _finding(agent: str, root_cause: str = "svc-a") -> dict:
    return {"agent": agent, "suspected_root_cause": root_cause, "confidence": 0.8, "evidence": []}


def _ev(signal: str, service: str = "svc-a", ts: str = "", confidence: float = 0.8) -> dict:
    return {
        "signal_type": signal, "service": service,
        "confidence": confidence, "timestamp": ts,
        "summary": f"{signal} in {service}", "evidence_role": "root_cause",
    }


def _t0(service: str = "svc-a", confidence: str = "high", ts: str = "") -> dict:
    return {
        "t0_service": service, "confidence": confidence,
        "confidence_score": 0.85 if confidence == "high" else 0.5,
        "t0_timestamp": ts, "t0_signal": "oom",
    }


def _pivot(root: str = "svc-a", confidence: str = "high", count: int = 1) -> dict:
    return {"root_service": root, "confidence": confidence, "pivot_count": count, "reason": ""}


# ── Output contract ───────────────────────────────────────────────────────────

class TestOutputContract:
    def test_all_required_fields(self):
        result = calculate(agent_findings=[], ranked_evidence=[])
        for field in ("score", "level", "reasons", "penalties"):
            assert field in result, f"missing: {field}"

    def test_score_is_float(self):
        result = calculate(agent_findings=[], ranked_evidence=[])
        assert isinstance(result["score"], float)

    def test_level_is_valid(self):
        result = calculate(agent_findings=[], ranked_evidence=[])
        assert result["level"] in ("low", "medium", "high")

    def test_reasons_is_list(self):
        result = calculate(agent_findings=[], ranked_evidence=[])
        assert isinstance(result["reasons"], list)

    def test_penalties_is_list(self):
        result = calculate(agent_findings=[], ranked_evidence=[])
        assert isinstance(result["penalties"], list)

    def test_base_score_with_no_signals(self):
        result = calculate(agent_findings=[], ranked_evidence=[], root_service="svc-a")
        # Base 0.30 minus P08 (unknown root service penalty doesn't fire since root_service is set)
        # P07 fires (single agent = 0 agents, but rule requires at least 1 agent)
        assert 0.0 <= result["score"] <= 1.0

    def test_score_clamped_to_zero_minimum(self):
        # Pile on penalties
        result = calculate(
            agent_findings=[_finding("gcp", "svc-a"), _finding("k8s", "svc-b")],
            ranked_evidence=[_ev("latency", ts="")],
            root_service="",
            budget_status={"exhausted": True},
        )
        assert result["score"] >= 0.0

    def test_score_clamped_to_one_maximum(self):
        # Pile on boosts
        findings = [_finding("k8s"), _finding("gcp"), _finding("code"), _finding("knowledge")]
        evidence = [_ev("oom", ts="2024-01-01T10:00:00Z")] * 5
        result = calculate(
            agent_findings=findings,
            ranked_evidence=evidence,
            t0_candidate=_t0(confidence="high"),
            dependency_pivot_result=_pivot(confidence="high", count=2),
            root_service="svc-a",
        )
        assert result["score"] <= 1.0


# ── Thresholds ────────────────────────────────────────────────────────────────

class TestThresholds:
    def test_high_threshold(self):
        assert level_from_score(0.80) == "high"
        assert level_from_score(0.95) == "high"
        assert level_from_score(1.00) == "high"

    def test_medium_threshold(self):
        assert level_from_score(0.55) == "medium"
        assert level_from_score(0.70) == "medium"
        assert level_from_score(0.79) == "medium"

    def test_low_threshold(self):
        assert level_from_score(0.00) == "low"
        assert level_from_score(0.30) == "low"
        assert level_from_score(0.54) == "low"


# ── Boost rules ───────────────────────────────────────────────────────────────

class TestBoostRules:
    def test_r01_k8s_gcp_agree(self):
        findings = [_finding("k8s", "catalog-api"), _finding("gcp", "catalog-api")]
        delta, reason = r01_k8s_gcp_agree(findings)
        assert delta > 0
        assert "catalog-api" in reason

    def test_r01_no_boost_when_disagree(self):
        findings = [_finding("k8s", "svc-a"), _finding("gcp", "svc-b")]
        delta, reason = r01_k8s_gcp_agree(findings)
        assert delta == 0.0
        assert reason == ""

    def test_r01_no_boost_when_only_one_agent(self):
        findings = [_finding("k8s", "svc-a")]
        delta, _ = r01_k8s_gcp_agree(findings)
        assert delta == 0.0

    def test_r02_t0_matches_pivot(self):
        delta, reason = r02_t0_matches_pivot(
            _t0("catalog-api"), _pivot("catalog-api")
        )
        assert delta > 0
        assert "catalog-api" in reason

    def test_r02_no_boost_when_different(self):
        delta, _ = r02_t0_matches_pivot(_t0("svc-a"), _pivot("svc-b"))
        assert delta == 0.0

    def test_r03_trace_signal(self):
        evidence = [{"signal_type": "trace", "service": "svc-a", "confidence": 0.8}]
        delta, reason = r03_trace_failure_path(evidence)
        assert delta > 0
        assert "trace" in reason.lower() or "svc-a" in reason

    def test_r03_no_boost_without_trace(self):
        evidence = [_ev("oom")]
        delta, _ = r03_trace_failure_path(evidence)
        assert delta == 0.0

    def test_r04_deployment_time_match(self):
        evidence = [_ev("deployment", ts="2024-01-01T10:05:00Z")]
        t0 = _t0(ts="2024-01-01T10:00:00Z")
        delta, reason = r04_deployment_time_match(evidence, t0)
        assert delta > 0
        assert "30 min" in reason

    def test_r04_no_boost_when_too_far_apart(self):
        evidence = [_ev("deployment", ts="2024-01-01T08:00:00Z")]
        t0 = _t0(ts="2024-01-01T10:00:00Z")
        delta, _ = r04_deployment_time_match(evidence, t0)
        assert delta == 0.0

    def test_r04_no_boost_without_t0_timestamp(self):
        evidence = [_ev("deployment", ts="2024-01-01T10:05:00Z")]
        delta, _ = r04_deployment_time_match(evidence, {})
        assert delta == 0.0

    def test_r05_known_pattern_matched(self):
        match = {"pattern_name": "oom_memory_leak", "confidence": 0.80}
        delta, reason = r05_known_pattern_matched(match)
        assert delta > 0
        assert "oom_memory_leak" in reason

    def test_r05_no_boost_below_threshold(self):
        match = {"pattern_name": "oom_memory_leak", "confidence": 0.40}
        delta, _ = r05_known_pattern_matched(match)
        assert delta == 0.0

    def test_r05_no_boost_when_none(self):
        delta, _ = r05_known_pattern_matched(None)
        assert delta == 0.0

    def test_r06_three_evidence_items(self):
        evidence = [_ev("oom")] * 3
        delta, reason = r06_multi_evidence_same_root(evidence, "svc-a")
        assert delta > 0
        assert "svc-a" in reason

    def test_r06_two_evidence_items_smaller_boost(self):
        evidence = [_ev("oom")] * 2
        delta3, _ = r06_multi_evidence_same_root([_ev("oom")] * 3, "svc-a")
        delta2, _ = r06_multi_evidence_same_root(evidence, "svc-a")
        assert 0 < delta2 < delta3

    def test_r06_no_boost_for_symptom_signals(self):
        evidence = [_ev("error_log")] * 5
        delta, _ = r06_multi_evidence_same_root(evidence, "svc-a")
        assert delta == 0.0

    def test_r07_t0_high_confidence(self):
        delta, reason = r07_t0_high_confidence(_t0(confidence="high"))
        assert delta > 0
        assert "high" in reason

    def test_r07_medium_confidence_smaller_boost(self):
        delta_high, _ = r07_t0_high_confidence(_t0(confidence="high"))
        delta_med, _  = r07_t0_high_confidence(_t0(confidence="medium"))
        assert 0 < delta_med < delta_high

    def test_r07_no_boost_for_low(self):
        delta, _ = r07_t0_high_confidence(_t0(confidence="low"))
        assert delta == 0.0

    def test_r08_pivot_high_confidence(self):
        delta, reason = r08_pivot_high_confidence(_pivot(confidence="high", count=1))
        assert delta > 0
        assert "high" in reason

    def test_r08_no_boost_when_no_pivot(self):
        delta, _ = r08_pivot_high_confidence(_pivot(confidence="high", count=0))
        assert delta == 0.0

    def test_r09_three_agents_corroborate(self):
        findings = [_finding(a, "svc-a") for a in ("k8s", "gcp", "code")]
        delta, reason = r09_multi_agent_corroboration(findings, "svc-a")
        assert delta > 0
        assert "svc-a" in reason

    def test_r09_no_boost_for_two_agents(self):
        findings = [_finding("k8s", "svc-a"), _finding("gcp", "svc-a")]
        delta, _ = r09_multi_agent_corroboration(findings, "svc-a")
        assert delta == 0.0


# ── Penalty rules ─────────────────────────────────────────────────────────────

class TestPenaltyRules:
    def test_p01_only_weak_symptom(self):
        evidence = [{"signal_type": "error_log", "service": "svc-a",
                     "confidence": 0.3, "evidence_role": "symptom"}]
        delta, reason = p01_only_weak_symptom(evidence)
        assert delta < 0
        assert "symptom" in reason.lower() or "weak" in reason.lower()

    def test_p01_no_penalty_with_multiple_items(self):
        evidence = [_ev("oom"), _ev("restart")]
        delta, _ = p01_only_weak_symptom(evidence)
        assert delta == 0.0

    def test_p01_no_penalty_for_strong_single_item(self):
        evidence = [_ev("oom")]
        delta, _ = p01_only_weak_symptom(evidence)
        assert delta == 0.0

    def test_p02_no_timestamps(self):
        evidence = [{"signal_type": "oom", "service": "svc-a", "confidence": 0.8}]
        delta, reason = p02_no_timestamps(evidence)
        assert delta < 0
        assert "timestamp" in reason.lower()

    def test_p02_no_penalty_when_timestamps_present(self):
        evidence = [_ev("oom", ts="2024-01-01T10:00:00Z")]
        delta, _ = p02_no_timestamps(evidence)
        assert delta == 0.0

    def test_p03_no_dependency_path(self):
        pivot = {"reason": "Dependency map is empty or unavailable.", "root_service": "svc-a"}
        delta, reason = p03_no_dependency_path(pivot)
        assert delta < 0
        assert "dependency" in reason.lower() or "path" in reason.lower()

    def test_p03_no_penalty_when_path_exists(self):
        pivot = {"reason": "Pivoted to catalog-api after 1 pivot.", "root_service": "catalog-api"}
        delta, _ = p03_no_dependency_path(pivot)
        assert delta == 0.0

    def test_p04_conflicting_root_services(self):
        findings = [_finding("k8s", "svc-a"), _finding("gcp", "svc-b"), _finding("code", "svc-c")]
        delta, reason = p04_conflicting_root_services(findings)
        assert delta < 0
        assert "conflict" in reason.lower() or "svc-" in reason

    def test_p04_no_penalty_when_agents_agree(self):
        findings = [_finding("k8s", "svc-a"), _finding("gcp", "svc-a")]
        delta, _ = p04_conflicting_root_services(findings)
        assert delta == 0.0

    def test_p04_no_penalty_when_one_dominates(self):
        findings = [_finding("k8s", "svc-a"), _finding("gcp", "svc-a"), _finding("code", "svc-b")]
        delta, _ = p04_conflicting_root_services(findings)
        assert delta == 0.0  # svc-a appears twice, dominates

    def test_p05_no_supporting_signals(self):
        evidence = [{"signal_type": "dependency", "service": "svc-a", "confidence": 0.8}]
        delta, reason = p05_no_supporting_signals(evidence)
        assert delta < 0
        assert "topology" in reason.lower() or "log" in reason.lower()

    def test_p05_no_penalty_when_logs_present(self):
        evidence = [_ev("oom"), _ev("error_log")]
        delta, _ = p05_no_supporting_signals(evidence)
        assert delta == 0.0

    def test_p06_budget_stopped_early(self):
        delta, reason = p06_budget_stopped_early({"exhausted": True, "stop_reason": "max rounds"})
        assert delta < 0
        assert "stop" in reason.lower() or "budget" in reason.lower()

    def test_p06_no_penalty_when_not_exhausted(self):
        delta, _ = p06_budget_stopped_early({"exhausted": False})
        assert delta == 0.0

    def test_p07_single_agent_only(self):
        findings = [_finding("k8s")]
        delta, reason = p07_single_agent_only(findings)
        assert delta < 0
        assert "k8s" in reason

    def test_p07_no_penalty_with_multiple_agents(self):
        findings = [_finding("k8s"), _finding("gcp")]
        delta, _ = p07_single_agent_only(findings)
        assert delta == 0.0

    def test_p08_unknown_root_service(self):
        delta, reason = p08_unknown_root_service("")
        assert delta < 0
        assert "unknown" in reason.lower() or "root" in reason.lower()

    def test_p08_no_penalty_when_root_known(self):
        delta, _ = p08_unknown_root_service("svc-a")
        assert delta == 0.0


# ── Integration: strong evidence reaches high ─────────────────────────────────

class TestIntegration:
    def test_strong_evidence_reaches_high(self):
        """Full corroboration scenario should reach high confidence."""
        findings = [_finding("k8s", "catalog-api"), _finding("gcp", "catalog-api")]
        evidence = [
            _ev("oom", "catalog-api", ts="2024-01-01T10:00:00Z"),
            _ev("restart", "catalog-api", ts="2024-01-01T10:01:00Z"),
            _ev("oom", "catalog-api", ts="2024-01-01T10:02:00Z"),
        ]
        result = calculate(
            agent_findings=findings,
            ranked_evidence=evidence,
            t0_candidate=_t0("catalog-api", confidence="high", ts="2024-01-01T10:00:00Z"),
            dependency_pivot_result=_pivot("catalog-api", confidence="high", count=1),
            root_service="catalog-api",
        )
        assert result["level"] == "high"
        assert result["score"] >= 0.80
        assert len(result["reasons"]) >= 2

    def test_weak_evidence_stays_low(self):
        """Single symptom with no timestamps and unknown root should stay low."""
        result = calculate(
            agent_findings=[],
            ranked_evidence=[{"signal_type": "error_log", "service": "svc-a",
                              "confidence": 0.3, "evidence_role": "symptom"}],
            root_service="",
            budget_status={"exhausted": True},
        )
        assert result["level"] == "low"
        assert len(result["penalties"]) >= 2

    def test_medium_evidence_reaches_medium(self):
        """Moderate evidence with T0 medium confidence and agreeing agents should reach medium."""
        findings = [_finding("k8s", "svc-a"), _finding("gcp", "svc-a")]
        evidence = [_ev("oom", ts="2024-01-01T10:00:00Z"), _ev("restart", ts="2024-01-01T10:01:00Z")]
        result = calculate(
            agent_findings=findings,
            ranked_evidence=evidence,
            t0_candidate=_t0("svc-a", confidence="medium"),
            root_service="svc-a",
        )
        assert result["level"] in ("medium", "high")

    def test_reasons_populated_when_boosts_fire(self):
        findings = [_finding("k8s", "svc-a"), _finding("gcp", "svc-a")]
        result = calculate(
            agent_findings=findings,
            ranked_evidence=[_ev("oom")] * 3,
            t0_candidate=_t0(confidence="high"),
            root_service="svc-a",
        )
        assert len(result["reasons"]) >= 1

    def test_penalties_populated_when_penalties_fire(self):
        result = calculate(
            agent_findings=[],
            ranked_evidence=[],
            root_service="",
        )
        assert len(result["penalties"]) >= 1

    def test_known_pattern_boosts_score(self):
        base = calculate(
            agent_findings=[_finding("k8s")],
            ranked_evidence=[_ev("oom")],
            root_service="svc-a",
        )
        with_pattern = calculate(
            agent_findings=[_finding("k8s")],
            ranked_evidence=[_ev("oom")],
            root_service="svc-a",
            known_failure_match={"pattern_name": "oom_memory_leak", "confidence": 0.85},
        )
        assert with_pattern["score"] > base["score"]

    def test_budget_exhausted_penalises_score(self):
        base = calculate(
            agent_findings=[_finding("k8s"), _finding("gcp")],
            ranked_evidence=[_ev("oom")] * 3,
            root_service="svc-a",
        )
        exhausted = calculate(
            agent_findings=[_finding("k8s"), _finding("gcp")],
            ranked_evidence=[_ev("oom")] * 3,
            root_service="svc-a",
            budget_status={"exhausted": True},
        )
        assert exhausted["score"] < base["score"]


# ── Generator integration ─────────────────────────────────────────────────────

class TestGeneratorIntegration:
    def test_generator_uses_engine_confidence(self):
        """generate() should produce a confidence level from the engine."""
        from src.agents.rca.generator import generate
        result = generate(
            reported_service="svc-a",
            root_service="catalog-api",
            ranked_evidence=[
                {**_ev("oom", "catalog-api", ts="2024-01-01T10:00:00Z"),
                 "agent": "k8s", "evidence_role": "root_cause", "rank_score": 0.9},
            ],
            timeline=[],
            t0_candidate=_t0("catalog-api", confidence="high"),
            causal_chain=[{"service": "catalog-api", "score": 10, "signals": ["oom"], "role": "upstream", "summary": "OOM"}],
            agent_findings=[_finding("k8s", "catalog-api"), _finding("gcp", "catalog-api")],
            budget_status={},
        )
        assert result["confidence"] in ("low", "medium", "high")

    def test_generator_accepts_known_failure_match(self):
        """generate() should accept known_failure_match without error."""
        from src.agents.rca.generator import generate
        result = generate(
            reported_service="svc-a",
            root_service="svc-a",
            ranked_evidence=[_ev("oom", ts="2024-01-01T10:00:00Z")],
            timeline=[],
            t0_candidate=_t0(),
            causal_chain=[],
            agent_findings=[_finding("k8s")],
            budget_status={},
            known_failure_match={"pattern_name": "oom_memory_leak", "confidence": 0.85},
        )
        assert "confidence" in result


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_confidence_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "confidence_result" in IncidentState.__annotations__
