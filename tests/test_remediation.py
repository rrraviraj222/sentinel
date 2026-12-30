"""
Tests for Step 30 — AI-Assisted Remediation Recommendations.

Covers:
- safety_checker: read-only actions → READ_ONLY, risk=low, no approval
- safety_checker: kubectl rollout undo → WRITE_SAFE, risk=medium, requires approval
- safety_checker: kubectl set resources → WRITE_RISKY, requires approval
- safety_checker: escalate → ESCALATE, risk=low, no approval
- safety_checker: is_safe_to_auto_execute: all read-only → True
- safety_checker: is_safe_to_auto_execute: any write → False
- safety_checker: overall_risk_level: max across actions
- safety_checker: overall_risk_level: boosted by blast radius severity
- safety_checker: approval_reason includes blast radius when high
- recommender: output contract (all required fields)
- recommender: recommended_actions is list of dicts with required fields
- recommender: safe_to_auto_execute is False when write actions present
- recommender: requires_human_approval True when write actions present
- recommender: OOM signal → memory-related immediate actions
- recommender: deployment signal → rollback-related actions
- recommender: latency signal → resource pressure actions
- recommender: dependency signal → upstream check actions
- recommender: known_failure_pattern overrides signal detection
- recommender: rollback_plan is non-empty string
- recommender: verification_steps is non-empty list
- recommender: rca_summary mentions root service and signal
- recommender: escalation_note when blast radius is high
- recommender: owner_team inferred from service name
- recommender: owner_team from service_profile
- recommender: priority ordering: immediate before short_term before long_term
- FinalRCA schema has remediation field
- generator.generate() populates remediation field
- IncidentState has remediation_result field
"""
import pytest
from src.agents.remediation.safety_checker import (
    check_safety, is_safe_to_auto_execute, overall_risk_level,
)
from src.agents.remediation.recommender import recommend


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _ev(signal: str, service: str = "catalog-api") -> dict:
    return {"signal_type": signal, "service": service, "confidence": 0.9,
            "summary": f"{signal} in {service}", "evidence_role": "root_cause"}


def _conf(level: str = "high") -> dict:
    return {"level": level, "score": 0.85 if level == "high" else 0.55, "reasons": [], "penalties": []}


def _blast(severity: str = "low") -> dict:
    return {"severity": severity, "affected_services": ["svc-a"], "rca_note": ""}


# ── safety_checker ────────────────────────────────────────────────────────────

class TestSafetyChecker:
    def test_read_only_kubectl_get(self):
        result = check_safety(["kubectl get pods -n production -l app=svc-a"])
        assert result[0]["category"] == "READ_ONLY"
        assert result[0]["risk_level"] == "low"
        assert result[0]["requires_approval"] is False

    def test_read_only_kubectl_logs(self):
        result = check_safety(["kubectl logs -n production -l app=svc-a --previous"])
        assert result[0]["category"] == "READ_ONLY"
        assert result[0]["requires_approval"] is False

    def test_read_only_gcloud_logging(self):
        result = check_safety(["gcloud logging read 'severity>=ERROR' --limit=50"])
        assert result[0]["category"] == "READ_ONLY"
        assert result[0]["risk_level"] == "low"

    def test_write_safe_rollout_undo(self):
        result = check_safety(["[WRITE — requires approval] kubectl rollout undo deployment/svc -n production"])
        assert result[0]["category"] == "WRITE_SAFE"
        assert result[0]["risk_level"] == "medium"
        assert result[0]["requires_approval"] is True

    def test_write_risky_set_resources(self):
        result = check_safety(["[WRITE — requires approval] kubectl set resources deployment/svc -n production --limits=memory=1Gi"])
        assert result[0]["category"] == "WRITE_RISKY"
        assert result[0]["requires_approval"] is True

    def test_escalate_category(self):
        result = check_safety(["Escalate to on-call engineer"])
        assert result[0]["category"] == "ESCALATE"
        assert result[0]["risk_level"] == "low"
        assert result[0]["requires_approval"] is False

    def test_safe_to_suggest_always_true(self):
        result = check_safety(["kubectl delete pod svc-a-xxx"])
        assert result[0]["safe_to_suggest"] is True

    def test_is_safe_to_auto_execute_all_read_only(self):
        actions = [
            "kubectl get pods -n production",
            "kubectl logs -n production -l app=svc-a",
        ]
        assert is_safe_to_auto_execute(actions) is True

    def test_is_safe_to_auto_execute_any_write_false(self):
        actions = [
            "kubectl get pods -n production",
            "[WRITE — requires approval] kubectl rollout undo deployment/svc",
        ]
        assert is_safe_to_auto_execute(actions) is False

    def test_is_safe_to_auto_execute_empty_false(self):
        assert is_safe_to_auto_execute([]) is False

    def test_overall_risk_max_across_actions(self):
        safeties = [
            {"risk_level": "low", "requires_approval": False},
            {"risk_level": "high", "requires_approval": True},
        ]
        assert overall_risk_level(safeties) == "high"

    def test_overall_risk_boosted_by_blast_radius(self):
        safeties = [{"risk_level": "low", "requires_approval": False}]
        assert overall_risk_level(safeties, blast_radius_severity="critical") == "medium"

    def test_approval_reason_includes_blast_radius(self):
        result = check_safety(
            ["[WRITE — requires approval] kubectl rollout undo deployment/svc"],
            blast_radius_severity="high",
        )
        assert "blast radius" in result[0]["approval_reason"].lower()

    def test_approval_reason_includes_confidence(self):
        result = check_safety(
            ["[WRITE — requires approval] kubectl rollout undo deployment/svc"],
            confidence="low",
        )
        assert "confidence" in result[0]["approval_reason"].lower()


# ── recommender output contract ───────────────────────────────────────────────

class TestRecommenderOutputContract:
    def test_all_required_fields(self):
        result = recommend("svc-a", "OOMKilled")
        for f in ("recommended_actions", "safe_to_auto_execute", "requires_human_approval",
                  "risk_level", "rollback_plan", "verification_steps",
                  "owner_team", "escalation_note", "rca_summary"):
            assert f in result, f"missing: {f}"

    def test_recommended_actions_is_list(self):
        result = recommend("svc-a", "OOMKilled")
        assert isinstance(result["recommended_actions"], list)

    def test_recommended_action_has_required_fields(self):
        result = recommend("svc-a", "OOMKilled", ranked_evidence=[_ev("oom")])
        if result["recommended_actions"]:
            action = result["recommended_actions"][0]
            for f in ("priority", "action", "rationale", "category", "risk_level", "requires_approval"):
                assert f in action, f"missing: {f}"

    def test_verification_steps_is_list(self):
        result = recommend("svc-a", "OOMKilled")
        assert isinstance(result["verification_steps"], list)

    def test_rollback_plan_is_string(self):
        result = recommend("svc-a", "OOMKilled")
        assert isinstance(result["rollback_plan"], str)

    def test_rca_summary_is_string(self):
        result = recommend("svc-a", "OOMKilled")
        assert isinstance(result["rca_summary"], str)


# ── recommender: signal-based actions ────────────────────────────────────────

class TestRecommenderSignals:
    def test_oom_signal_memory_actions(self):
        result = recommend(
            "catalog-api", "OOMKilled",
            ranked_evidence=[_ev("oom", "catalog-api")],
        )
        all_actions = " ".join(a["action"] for a in result["recommended_actions"])
        assert "memory" in all_actions.lower() or "oom" in all_actions.lower() or "top" in all_actions.lower()

    def test_deployment_signal_rollback_actions(self):
        result = recommend(
            "svc-a", "deployment caused error spike",
            ranked_evidence=[_ev("deployment", "svc-a")],
        )
        all_actions = " ".join(a["action"] for a in result["recommended_actions"])
        assert "rollout" in all_actions.lower() or "deploy" in all_actions.lower()

    def test_latency_signal_resource_actions(self):
        result = recommend(
            "svc-a", "high latency",
            ranked_evidence=[_ev("latency", "svc-a")],
        )
        all_actions = " ".join(a["action"] for a in result["recommended_actions"])
        assert "top" in all_actions.lower() or "resource" in all_actions.lower() or "trace" in all_actions.lower()

    def test_dependency_signal_upstream_actions(self):
        result = recommend(
            "svc-a", "upstream connection refused",
            ranked_evidence=[_ev("dependency", "svc-a")],
        )
        all_actions = " ".join(a["action"] for a in result["recommended_actions"])
        assert "upstream" in all_actions.lower() or "dependency" in all_actions.lower() or "pods" in all_actions.lower()

    def test_known_failure_pattern_overrides_signal(self):
        # oom_memory_leak pattern should produce OOM actions even with latency evidence
        result = recommend(
            "svc-a", "latency spike",
            ranked_evidence=[_ev("latency", "svc-a")],
            known_failure_pattern={"pattern_name": "oom_memory_leak", "confidence": 0.85},
        )
        all_actions = " ".join(a["action"] for a in result["recommended_actions"])
        assert "memory" in all_actions.lower() or "oom" in all_actions.lower() or "top" in all_actions.lower()


# ── recommender: safety properties ───────────────────────────────────────────

class TestRecommenderSafety:
    def test_safe_to_auto_execute_false_when_write_actions(self):
        result = recommend(
            "svc-a", "OOMKilled",
            ranked_evidence=[_ev("oom")],
            confidence_result=_conf("high"),
        )
        # OOM high confidence includes write action → not safe to auto-execute
        assert result["safe_to_auto_execute"] is False

    def test_requires_human_approval_when_write_actions(self):
        result = recommend(
            "svc-a", "deployment rollback needed",
            ranked_evidence=[_ev("deployment")],
            confidence_result=_conf("high"),
        )
        assert result["requires_human_approval"] is True

    def test_risk_level_valid(self):
        result = recommend("svc-a", "OOMKilled")
        assert result["risk_level"] in ("low", "medium", "high")

    def test_rollback_plan_non_empty_for_oom(self):
        result = recommend(
            "svc-a", "OOMKilled",
            ranked_evidence=[_ev("oom")],
        )
        assert len(result["rollback_plan"]) > 5

    def test_verification_steps_non_empty(self):
        result = recommend(
            "svc-a", "OOMKilled",
            ranked_evidence=[_ev("oom")],
        )
        assert len(result["verification_steps"]) >= 1


# ── recommender: escalation and owner ────────────────────────────────────────

class TestRecommenderEscalation:
    def test_escalation_note_when_blast_radius_high(self):
        result = recommend(
            "svc-a", "OOMKilled",
            blast_radius=_blast("high"),
            confidence_result=_conf("high"),
        )
        assert len(result["escalation_note"]) > 0

    def test_no_escalation_note_when_low_blast_high_confidence(self):
        result = recommend(
            "svc-a", "OOMKilled",
            blast_radius=_blast("low"),
            confidence_result=_conf("high"),
        )
        # No escalation needed for low blast + high confidence
        assert result["escalation_note"] == ""

    def test_owner_team_from_service_name(self):
        result = recommend("schedulering-service", "OOMKilled")
        assert result["owner_team"] == "planning-team"

    def test_owner_team_from_service_profile(self):
        profile = {"owners": ["infra-team"], "role": "worker"}
        result = recommend("svc-a", "OOMKilled", service_profile=profile)
        assert result["owner_team"] == "infra-team"

    def test_rca_summary_mentions_root_service(self):
        result = recommend("catalog-api", "OOMKilled", ranked_evidence=[_ev("oom")])
        assert "catalog-api" in result["rca_summary"]

    def test_rca_summary_mentions_signal(self):
        result = recommend("catalog-api", "OOMKilled", ranked_evidence=[_ev("oom")])
        assert "OOM" in result["rca_summary"] or "oom" in result["rca_summary"].lower()


# ── recommender: priority ordering ───────────────────────────────────────────

class TestRecommenderPriority:
    def test_immediate_actions_come_first(self):
        result = recommend("svc-a", "OOMKilled", ranked_evidence=[_ev("oom")])
        priorities = [a["priority"] for a in result["recommended_actions"]]
        if "immediate" in priorities and "short_term" in priorities:
            assert priorities.index("immediate") < priorities.index("short_term")

    def test_short_term_before_long_term(self):
        result = recommend("svc-a", "OOMKilled", ranked_evidence=[_ev("oom")])
        priorities = [a["priority"] for a in result["recommended_actions"]]
        if "short_term" in priorities and "long_term" in priorities:
            assert priorities.index("short_term") < priorities.index("long_term")


# ── FinalRCA schema ───────────────────────────────────────────────────────────

class TestFinalRCARemediation:
    def test_schema_has_remediation_field(self):
        from src.schemas.rca import FinalRCA
        f = FinalRCA()
        assert hasattr(f, "remediation")
        assert f.remediation == {}

    def test_model_dump_includes_remediation(self):
        from src.schemas.rca import FinalRCA
        d = FinalRCA().model_dump()
        assert "remediation" in d


# ── generator integration ─────────────────────────────────────────────────────

class TestGeneratorIntegration:
    def test_generator_populates_remediation(self):
        from src.agents.rca.generator import generate
        result = generate(
            reported_service="svc-a",
            root_service="catalog-api",
            ranked_evidence=[_ev("oom", "catalog-api")],
            timeline=[],
            t0_candidate={"t0_signal": "oom", "t0_service": "catalog-api",
                          "confidence": "high", "confidence_score": 0.85, "t0_timestamp": ""},
            causal_chain=[{"service": "svc-a"}, {"service": "catalog-api"}],
            agent_findings=[],
            budget_status={},
        )
        assert "remediation" in result
        assert isinstance(result["remediation"], dict)
        assert "recommended_actions" in result["remediation"]

    def test_generator_remediation_has_actions(self):
        from src.agents.rca.generator import generate
        result = generate(
            reported_service="svc-a",
            root_service="catalog-api",
            ranked_evidence=[_ev("oom", "catalog-api")],
            timeline=[],
            t0_candidate={"t0_signal": "oom", "t0_service": "catalog-api",
                          "confidence": "high", "confidence_score": 0.85, "t0_timestamp": ""},
            causal_chain=[],
            agent_findings=[],
            budget_status={},
        )
        assert len(result["remediation"]["recommended_actions"]) >= 1


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_remediation_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "remediation_result" in IncidentState.__annotations__
