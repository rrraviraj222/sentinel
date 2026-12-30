"""
Tests for Step 24 — Production Runbook + Human Handoff.

Covers:
- generate_runbook() output contract (all required fields)
- generate_runbook(): high confidence + OOM → concrete steps + write note
- generate_runbook(): high confidence + deployment → rollback note
- generate_runbook(): medium confidence → safe debugging steps only
- generate_runbook(): low confidence → escalation, no write actions
- generate_runbook(): causal chain → upstream services checked
- generate_runbook(): escalation_needed=True when confidence=low
- generate_runbook(): escalation_needed=False when confidence=high + no risk signals
- generate_runbook(): owner_team inferred from service name
- generate_runbook(): no write actions in immediate_actions for low confidence
- build_handoff() output contract (all required fields)
- build_handoff(): high confidence + no escalation → positive summary
- build_handoff(): low confidence → escalation summary
- build_handoff(): medium confidence → verification recommended
- build_handoff(): limitations propagated to what_is_uncertain
- build_handoff(): similar incident context_note included
- build_handoff(): severity_hint P1 for low confidence + escalation
- build_handoff(): severity_hint P3 for high confidence + no escalation
- build_handoff(): suggested_next excludes WRITE actions
- FinalRCA schema has 4 new fields
- generator.generate() populates all 4 new fields
- IncidentState has runbook field
"""
import pytest
from src.agents.runbook.runbook_generator import generate_runbook
from src.agents.runbook.handoff import build_handoff


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _ev(signal: str, service: str = "catalog-api") -> dict:
    return {"signal_type": signal, "service": service, "confidence": 0.9,
            "summary": f"{signal} in {service}", "evidence_role": "root_cause"}


def _finding(agent: str, root_cause: str = "catalog-api") -> dict:
    return {"agent": agent, "suspected_root_cause": root_cause,
            "confidence": 0.8, "evidence": [], "limitations": []}


# ── generate_runbook() output contract ───────────────────────────────────────

class TestRunbookOutputContract:
    def test_all_required_fields(self):
        result = generate_runbook("svc-a", "high")
        for f in ("immediate_actions", "verification_steps", "rollback_steps",
                  "owner_team", "escalation_needed", "escalation_reason"):
            assert f in result, f"missing: {f}"

    def test_immediate_actions_is_list(self):
        result = generate_runbook("svc-a", "high")
        assert isinstance(result["immediate_actions"], list)

    def test_verification_steps_is_list(self):
        result = generate_runbook("svc-a", "high")
        assert isinstance(result["verification_steps"], list)

    def test_rollback_steps_is_list(self):
        result = generate_runbook("svc-a", "high")
        assert isinstance(result["rollback_steps"], list)

    def test_escalation_needed_is_bool(self):
        result = generate_runbook("svc-a", "high")
        assert isinstance(result["escalation_needed"], bool)


# ── High confidence + OOM ─────────────────────────────────────────────────────

class TestRunbookHighConfidenceOOM:
    def _call(self, **kwargs):
        return generate_runbook(
            root_service="catalog-api",
            confidence="high",
            signals={"oom", "restart"},
            namespace="production",
            ranked_evidence=[_ev("oom", "catalog-api"), _ev("restart", "catalog-api")],
            **kwargs,
        )

    def test_immediate_actions_not_empty(self):
        result = self._call()
        assert len(result["immediate_actions"]) >= 1

    def test_immediate_actions_mention_service(self):
        result = self._call()
        all_actions = " ".join(result["immediate_actions"])
        assert "catalog-api" in all_actions

    def test_write_action_has_approval_note(self):
        result = self._call()
        write_actions = [a for a in result["immediate_actions"] if "[WRITE" in a]
        for action in write_actions:
            assert "approval" in action.lower() or "confirm" in action.lower()

    def test_verification_steps_mention_memory(self):
        result = self._call()
        all_steps = " ".join(result["verification_steps"]).lower()
        assert "memory" in all_steps or "oom" in all_steps or "top" in all_steps

    def test_no_escalation_for_high_confidence(self):
        result = self._call()
        assert result["escalation_needed"] is False

    def test_rollback_steps_present(self):
        result = self._call()
        assert len(result["rollback_steps"]) >= 1


# ── High confidence + deployment ─────────────────────────────────────────────

class TestRunbookHighConfidenceDeployment:
    def _call(self):
        return generate_runbook(
            root_service="svc-a",
            confidence="high",
            signals={"deployment"},
            namespace="production",
        )

    def test_rollback_mentioned(self):
        result = self._call()
        all_rollback = " ".join(result["rollback_steps"]).lower()
        assert "rollback" in all_rollback or "undo" in all_rollback

    def test_rollback_has_write_approval_note(self):
        result = self._call()
        write_steps = [s for s in result["rollback_steps"] if "[WRITE" in s]
        assert len(write_steps) >= 1

    def test_immediate_actions_mention_rollout(self):
        result = self._call()
        all_actions = " ".join(result["immediate_actions"]).lower()
        assert "rollout" in all_actions or "deployment" in all_actions or "history" in all_actions


# ── Medium confidence ─────────────────────────────────────────────────────────

class TestRunbookMediumConfidence:
    def _call(self):
        return generate_runbook(
            root_service="svc-a",
            confidence="medium",
            signals={"error_log", "latency"},
            namespace="production",
        )

    def test_immediate_actions_present(self):
        result = self._call()
        assert len(result["immediate_actions"]) >= 1

    def test_no_write_actions_in_immediate(self):
        result = self._call()
        write_actions = [a for a in result["immediate_actions"] if "[WRITE" in a]
        assert len(write_actions) == 0

    def test_verification_steps_present(self):
        result = self._call()
        assert len(result["verification_steps"]) >= 1


# ── Low confidence ────────────────────────────────────────────────────────────

class TestRunbookLowConfidence:
    def _call(self):
        return generate_runbook(
            root_service="svc-a",
            confidence="low",
            signals={"error_log"},
            namespace="production",
        )

    def test_escalation_needed_true(self):
        result = self._call()
        assert result["escalation_needed"] is True

    def test_escalation_reason_not_empty(self):
        result = self._call()
        assert len(result["escalation_reason"]) > 5

    def test_no_write_actions_in_immediate(self):
        result = self._call()
        write_actions = [a for a in result["immediate_actions"] if "[WRITE" in a]
        assert len(write_actions) == 0

    def test_rollback_recommends_escalation(self):
        result = self._call()
        all_rollback = " ".join(result["rollback_steps"]).lower()
        assert "escalate" in all_rollback or "manual" in all_rollback or "no automated" in all_rollback


# ── Causal chain ──────────────────────────────────────────────────────────────

class TestRunbookCausalChain:
    def test_upstream_services_checked(self):
        chain = [
            {"service": "svc-a", "role": "reported"},
            {"service": "catalog-api", "role": "upstream"},
        ]
        result = generate_runbook(
            root_service="svc-a",
            confidence="high",
            signals={"error_log"},
            causal_chain=chain,
            namespace="production",
        )
        all_actions = " ".join(result["immediate_actions"])
        assert "catalog-api" in all_actions


# ── Owner inference ───────────────────────────────────────────────────────────

class TestRunbookOwnerInference:
    def test_plan_service_owner(self):
        result = generate_runbook("schedulering-service", "high")
        assert result["owner_team"] == "planning-team"

    def test_pdp_service_owner(self):
        result = generate_runbook("catalog-api", "high")
        assert result["owner_team"] == "product-team"

    def test_auth_service_owner(self):
        result = generate_runbook("auth-service", "high")
        assert result["owner_team"] == "platform-team"

    def test_unknown_service_empty_owner(self):
        result = generate_runbook("xyz-unknown-svc", "high")
        assert result["owner_team"] == ""

    def test_owner_from_agent_findings(self):
        findings = [{"agent": "k8s", "owner": "infra-team", "evidence": []}]
        result = generate_runbook("svc-a", "high", agent_findings=findings)
        assert result["owner_team"] == "infra-team"


# ── build_handoff() output contract ──────────────────────────────────────────

class TestHandoffOutputContract:
    def test_all_required_fields(self):
        result = build_handoff(
            confidence="high",
            escalation_needed=False,
            escalation_reason="",
            root_service="catalog-api",
            root_cause="OOMKilled",
        )
        for f in ("escalation_needed", "escalation_reason", "handoff_summary",
                  "what_is_known", "what_is_uncertain", "suggested_next",
                  "similar_incident", "severity_hint"):
            assert f in result, f"missing: {f}"

    def test_suggested_next_is_list(self):
        result = build_handoff("high", False, "", "svc-a", "OOM")
        assert isinstance(result["suggested_next"], list)

    def test_escalation_needed_is_bool(self):
        result = build_handoff("high", False, "", "svc-a", "OOM")
        assert isinstance(result["escalation_needed"], bool)


# ── build_handoff(): confidence levels ───────────────────────────────────────

class TestHandoffConfidenceLevels:
    def test_high_confidence_positive_summary(self):
        result = build_handoff(
            confidence="high",
            escalation_needed=False,
            escalation_reason="",
            root_service="catalog-api",
            root_cause="OOMKilled",
        )
        summary = result["handoff_summary"].lower()
        assert "high confidence" in summary or "completed" in summary

    def test_low_confidence_escalation_summary(self):
        result = build_handoff(
            confidence="low",
            escalation_needed=True,
            escalation_reason="Insufficient evidence",
            root_service="svc-a",
            root_cause="",
        )
        summary = result["handoff_summary"].lower()
        assert "low" in summary or "review" in summary or "escalat" in summary

    def test_medium_confidence_verification_recommended(self):
        result = build_handoff(
            confidence="medium",
            escalation_needed=False,
            escalation_reason="",
            root_service="svc-a",
            root_cause="Latency spike",
        )
        summary = result["handoff_summary"].lower()
        assert "medium" in summary or "verification" in summary or "manual" in summary


# ── build_handoff(): limitations ─────────────────────────────────────────────

class TestHandoffLimitations:
    def test_limitations_in_what_is_uncertain(self):
        result = build_handoff(
            confidence="medium",
            escalation_needed=False,
            escalation_reason="",
            root_service="svc-a",
            root_cause="OOM",
            limitations=["No k8s evidence collected", "No gcp evidence collected"],
        )
        uncertain = result["what_is_uncertain"].lower()
        assert "k8s" in uncertain or "gcp" in uncertain or "evidence" in uncertain

    def test_missing_k8s_in_suggested_next(self):
        result = build_handoff(
            confidence="high",
            escalation_needed=False,
            escalation_reason="",
            root_service="svc-a",
            root_cause="OOM",
            limitations=["No k8s evidence collected"],
        )
        all_steps = " ".join(result["suggested_next"]).lower()
        assert "k8s" in all_steps or "kubectl" in all_steps or "pod" in all_steps


# ── build_handoff(): similar incidents ───────────────────────────────────────

class TestHandoffSimilarIncidents:
    def test_similar_incident_note_included(self):
        similar = [{
            "incident_id": "INC-123",
            "similarity_score": 0.80,
            "context_note": "Similar to INC-123 (high similarity): catalog-api OOMKilled. Fix: Increase memory. (supporting context only).",
        }]
        result = build_handoff(
            confidence="high",
            escalation_needed=False,
            escalation_reason="",
            root_service="catalog-api",
            root_cause="OOM",
            similar_incidents=similar,
        )
        assert "INC-123" in result["similar_incident"]

    def test_low_similarity_not_included(self):
        similar = [{
            "incident_id": "INC-999",
            "similarity_score": 0.20,
            "context_note": "Some note",
        }]
        result = build_handoff(
            confidence="high",
            escalation_needed=False,
            escalation_reason="",
            root_service="svc-a",
            root_cause="OOM",
            similar_incidents=similar,
        )
        assert result["similar_incident"] == ""

    def test_no_similar_incidents_empty_note(self):
        result = build_handoff("high", False, "", "svc-a", "OOM", similar_incidents=[])
        assert result["similar_incident"] == ""


# ── build_handoff(): severity hints ──────────────────────────────────────────

class TestHandoffSeverityHints:
    def test_p1_for_low_confidence_and_escalation(self):
        result = build_handoff(
            confidence="low",
            escalation_needed=True,
            escalation_reason="Insufficient evidence",
            root_service="svc-a",
            root_cause="",
        )
        assert result["severity_hint"] == "P1"

    def test_p3_for_high_confidence_no_escalation(self):
        result = build_handoff(
            confidence="high",
            escalation_needed=False,
            escalation_reason="",
            root_service="svc-a",
            root_cause="OOM",
        )
        assert result["severity_hint"] == "P3"

    def test_p2_for_medium_confidence(self):
        result = build_handoff(
            confidence="medium",
            escalation_needed=False,
            escalation_reason="",
            root_service="svc-a",
            root_cause="Latency",
        )
        assert result["severity_hint"] == "P2"


# ── suggested_next excludes WRITE actions ────────────────────────────────────

class TestHandoffSuggestedNextSafe:
    def test_no_write_actions_in_suggested_next(self):
        runbook = {
            "immediate_actions": [
                "kubectl get pods -n production -l app=svc-a",
                "[WRITE — requires approval] kubectl set resources ...",
                "kubectl logs -n production -l app=svc-a",
            ]
        }
        result = build_handoff(
            confidence="high",
            escalation_needed=False,
            escalation_reason="",
            root_service="svc-a",
            root_cause="OOM",
            runbook=runbook,
        )
        for step in result["suggested_next"]:
            assert "[WRITE" not in step


# ── FinalRCA schema has new fields ────────────────────────────────────────────

class TestFinalRCANewFields:
    def test_schema_has_immediate_actions(self):
        from src.schemas.rca import FinalRCA
        f = FinalRCA()
        assert hasattr(f, "immediate_actions")
        assert f.immediate_actions == []

    def test_schema_has_verification_steps(self):
        from src.schemas.rca import FinalRCA
        f = FinalRCA()
        assert hasattr(f, "verification_steps")
        assert f.verification_steps == []

    def test_schema_has_rollback_steps(self):
        from src.schemas.rca import FinalRCA
        f = FinalRCA()
        assert hasattr(f, "rollback_steps")
        assert f.rollback_steps == []

    def test_schema_has_handoff_note(self):
        from src.schemas.rca import FinalRCA
        f = FinalRCA()
        assert hasattr(f, "handoff_note")
        assert f.handoff_note == {}

    def test_model_dump_includes_new_fields(self):
        from src.schemas.rca import FinalRCA
        d = FinalRCA().model_dump()
        for f in ("immediate_actions", "verification_steps", "rollback_steps", "handoff_note"):
            assert f in d, f"missing from model_dump: {f}"


# ── generator.generate() populates new fields ─────────────────────────────────

class TestGeneratorPopulatesRunbook:
    def _call(self, **kwargs):
        from src.agents.rca.generator import generate
        defaults = dict(
            reported_service="svc-a",
            root_service="catalog-api",
            ranked_evidence=[_ev("oom", "catalog-api")],
            timeline=[],
            t0_candidate={"t0_signal": "oom", "t0_service": "catalog-api", "confidence": "high",
                          "confidence_score": 0.85, "t0_timestamp": ""},
            causal_chain=[{"service": "svc-a"}, {"service": "catalog-api"}],
            agent_findings=[_finding("k8s", "catalog-api"), _finding("gcp", "catalog-api")],
            budget_status={},
        )
        defaults.update(kwargs)
        return generate(**defaults)

    def test_immediate_actions_populated(self):
        result = self._call()
        assert isinstance(result["immediate_actions"], list)
        assert len(result["immediate_actions"]) >= 1

    def test_verification_steps_populated(self):
        result = self._call()
        assert isinstance(result["verification_steps"], list)
        assert len(result["verification_steps"]) >= 1

    def test_rollback_steps_populated(self):
        result = self._call()
        assert isinstance(result["rollback_steps"], list)
        assert len(result["rollback_steps"]) >= 1

    def test_handoff_note_populated(self):
        result = self._call()
        assert isinstance(result["handoff_note"], dict)
        assert "handoff_summary" in result["handoff_note"]

    def test_similar_incidents_passed_to_handoff(self):
        similar = [{
            "incident_id": "INC-123",
            "similarity_score": 0.80,
            "context_note": "Similar to INC-123 (high similarity): catalog-api OOMKilled. (supporting context only).",
        }]
        result = self._call(similar_incidents=similar)
        note = result["handoff_note"].get("similar_incident", "")
        assert "INC-123" in note


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_runbook_in_state(self):
        from src.state.incident_state import IncidentState
        assert "runbook" in IncidentState.__annotations__
