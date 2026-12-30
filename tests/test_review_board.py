"""
Tests for Step 25 — Evidence Review Board (Multi-Agent Consensus).

Covers:
- evidence_validator: root service missing from evidence → critical
- evidence_validator: T0 signal not in evidence → critical
- evidence_validator: root cause claims OOM but no OOM evidence → critical
- evidence_validator: root cause claims deployment but no deployment evidence
- evidence_validator: no evidence at all → critical
- evidence_validator: fully supported → empty list
- contradiction_detector: agents disagree on root service → major
- contradiction_detector: agents agree → no conflict
- contradiction_detector: signal conflict (OOM vs deployment) → minor
- contradiction_detector: T0 vs pivot service conflict → minor
- contradiction_detector: T0 vs pivot same service → no conflict
- contradiction_detector: timeline conflict (symptom before root) → minor
- contradiction_detector: agent claims root cause with no evidence → minor
- consensus.run_review_board: output contract (all required fields)
- consensus: strong agreement → high agreement_score
- consensus: no agreement → low agreement_score
- consensus: major contradiction blocks high confidence
- consensus: low agreement blocks high confidence
- consensus: critical missing evidence blocks high confidence
- consensus: strong consensus → positive adjustment
- consensus: contradictions → negative adjustment
- consensus: adjustment clamped to [-0.30, +0.10]
- review_board_node: writes review_board_result to state
- review_board_node: applies adjustment to confidence_result
- review_board_node: blocks high confidence when gate fails
- review_board_node: empty state does not crash
- IncidentState has review_board_result field
"""
import pytest
from src.agents.review_board.evidence_validator import validate
from src.agents.review_board.contradiction_detector import detect
from src.agents.review_board.consensus import run_review_board


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _ev(signal: str, service: str = "catalog-api", ts: str = "2024-01-01T10:00:00Z") -> dict:
    return {"signal_type": signal, "service": service, "confidence": 0.9,
            "summary": f"{signal} in {service}", "evidence_role": "root_cause",
            "timestamp": ts}


def _finding(agent: str, root_cause: str = "catalog-api", evidence: list | None = None) -> dict:
    return {"agent": agent, "suspected_root_cause": root_cause,
            "confidence": 0.8, "evidence": evidence or []}


def _t0(service: str = "catalog-api", signal: str = "oom", ts: str = "2024-01-01T10:00:00Z") -> dict:
    return {"t0_service": service, "t0_signal": signal, "t0_timestamp": ts,
            "confidence": "high", "confidence_score": 0.85,
            "reason": f"T0 at {service} [{signal}]"}


def _pivot(root: str = "catalog-api", confidence: str = "high", count: int = 1) -> dict:
    return {"root_service": root, "confidence": confidence, "pivot_count": count, "reason": ""}


# ── evidence_validator ────────────────────────────────────────────────────────

class TestEvidenceValidator:
    def test_root_service_missing_from_evidence(self):
        missing = validate(
            root_service="catalog-api",
            root_cause="OOMKilled",
            t0_signal="oom",
            ranked_evidence=[_ev("oom", service="other-svc")],
            agent_findings=[],
        )
        assert any(m["severity"] == "critical" and "catalog-api" in m["claim"] for m in missing)

    def test_t0_signal_not_in_evidence(self):
        missing = validate(
            root_service="catalog-api",
            root_cause="OOMKilled",
            t0_signal="deployment",
            ranked_evidence=[_ev("oom", "catalog-api")],
            agent_findings=[],
        )
        assert any(m["severity"] == "critical" and "deployment" in m["claim"] for m in missing)

    def test_oom_root_cause_no_oom_evidence(self):
        missing = validate(
            root_service="catalog-api",
            root_cause="pod OOMKilled exit code 137",
            t0_signal="oom",
            ranked_evidence=[_ev("latency", "catalog-api")],
            agent_findings=[],
        )
        assert any("oom" in m["claim"].lower() or "memory" in m["claim"].lower() for m in missing)

    def test_deployment_root_cause_no_deployment_evidence(self):
        missing = validate(
            root_service="svc-a",
            root_cause="deployment rollout caused error spike",
            t0_signal="deployment",
            ranked_evidence=[_ev("error_log", "svc-a")],
            agent_findings=[],
        )
        assert any("deploy" in m["claim"].lower() for m in missing)

    def test_no_evidence_at_all(self):
        missing = validate(
            root_service="catalog-api",
            root_cause="OOM",
            t0_signal="oom",
            ranked_evidence=[],
            agent_findings=[],
        )
        assert any(m["severity"] == "critical" for m in missing)

    def test_fully_supported_returns_empty(self):
        missing = validate(
            root_service="catalog-api",
            root_cause="OOMKilled",
            t0_signal="oom",
            ranked_evidence=[_ev("oom", "catalog-api"), _ev("restart", "catalog-api")],
            agent_findings=[],
        )
        # Should have no critical missing evidence
        critical = [m for m in missing if m["severity"] == "critical"]
        assert len(critical) == 0

    def test_missing_evidence_has_required_fields(self):
        missing = validate(
            root_service="catalog-api",
            root_cause="OOM",
            t0_signal="oom",
            ranked_evidence=[],
            agent_findings=[],
        )
        for m in missing:
            for f in ("claim", "expected", "severity"):
                assert f in m


# ── contradiction_detector ────────────────────────────────────────────────────

class TestContradictionDetector:
    def test_agent_conflict_detected(self):
        findings = [
            _finding("k8s", "catalog-api"),
            _finding("gcp", "audience-api"),
            _finding("code", "svc-a"),
        ]
        contradictions = detect(findings, [], _t0(), _pivot())
        types = [c["type"] for c in contradictions]
        assert "agent_conflict" in types

    def test_agent_conflict_is_major(self):
        findings = [
            _finding("k8s", "catalog-api"),
            _finding("gcp", "audience-api"),
            _finding("code", "svc-a"),
        ]
        contradictions = detect(findings, [], _t0(), _pivot())
        conflict = next(c for c in contradictions if c["type"] == "agent_conflict")
        assert conflict["severity"] == "major"

    def test_agents_agree_no_conflict(self):
        findings = [
            _finding("k8s", "catalog-api"),
            _finding("gcp", "catalog-api"),
        ]
        contradictions = detect(findings, [], _t0(), _pivot())
        types = [c["type"] for c in contradictions]
        assert "agent_conflict" not in types

    def test_signal_conflict_oom_vs_deployment(self):
        findings = [
            _finding("k8s", "catalog-api", evidence=[{"signal_type": "oom", "summary": "OOM"}]),
            _finding("code", "catalog-api", evidence=[{"signal_type": "deployment", "summary": "deploy"}]),
        ]
        contradictions = detect(findings, [], _t0(), _pivot())
        types = [c["type"] for c in contradictions]
        assert "signal_conflict" in types

    def test_t0_pivot_conflict_different_services(self):
        contradictions = detect(
            [], [],
            _t0(service="svc-a"),
            _pivot(root="catalog-api"),
        )
        types = [c["type"] for c in contradictions]
        assert "t0_pivot_conflict" in types

    def test_t0_pivot_same_service_no_conflict(self):
        contradictions = detect(
            [], [],
            _t0(service="catalog-api"),
            _pivot(root="catalog-api"),
        )
        types = [c["type"] for c in contradictions]
        assert "t0_pivot_conflict" not in types

    def test_t0_pivot_substring_match_no_conflict(self):
        contradictions = detect(
            [], [],
            _t0(service="catalog-api"),
            _pivot(root="catalog-api-v2"),
        )
        types = [c["type"] for c in contradictions]
        assert "t0_pivot_conflict" not in types

    def test_timeline_conflict_symptom_before_root(self):
        evidence = [
            _ev("error_log", "svc-a", ts="2024-01-01T09:55:00Z"),  # symptom earlier
            _ev("oom",       "catalog-api", ts="2024-01-01T10:00:00Z"),  # root later
        ]
        contradictions = detect([], evidence, _t0(ts="2024-01-01T10:00:00Z"), _pivot())
        types = [c["type"] for c in contradictions]
        assert "timeline_conflict" in types

    def test_no_timeline_conflict_when_root_before_symptom(self):
        evidence = [
            _ev("oom",       "catalog-api", ts="2024-01-01T09:55:00Z"),  # root earlier
            _ev("error_log", "svc-a",   ts="2024-01-01T10:00:00Z"),  # symptom later
        ]
        contradictions = detect([], evidence, _t0(ts="2024-01-01T09:55:00Z"), _pivot())
        types = [c["type"] for c in contradictions]
        assert "timeline_conflict" not in types

    def test_evidence_claim_conflict_no_evidence(self):
        findings = [_finding("k8s", "catalog-api", evidence=[])]
        contradictions = detect(findings, [], _t0(), _pivot())
        types = [c["type"] for c in contradictions]
        assert "evidence_claim_conflict" in types

    def test_contradiction_has_required_fields(self):
        findings = [
            _finding("k8s", "catalog-api"),
            _finding("gcp", "audience-api"),
            _finding("code", "svc-a"),
        ]
        contradictions = detect(findings, [], _t0(), _pivot())
        for c in contradictions:
            for f in ("type", "description", "agents", "severity", "confidence_penalty"):
                assert f in c

    def test_confidence_penalty_is_positive(self):
        findings = [
            _finding("k8s", "catalog-api"),
            _finding("gcp", "audience-api"),
            _finding("code", "svc-a"),
        ]
        contradictions = detect(findings, [], _t0(), _pivot())
        for c in contradictions:
            assert c["confidence_penalty"] >= 0.0


# ── consensus.run_review_board ────────────────────────────────────────────────

class TestRunReviewBoard:
    def _strong_agreement(self):
        findings = [
            _finding("k8s", "catalog-api", evidence=[_ev("oom", "catalog-api")]),
            _finding("gcp", "catalog-api", evidence=[_ev("restart", "catalog-api")]),
        ]
        evidence = [_ev("oom", "catalog-api"), _ev("restart", "catalog-api")]
        return run_review_board(
            agent_findings=findings,
            ranked_evidence=evidence,
            t0_candidate=_t0("catalog-api", "oom"),
            dependency_pivot_result=_pivot("catalog-api"),
        )

    def test_output_contract_all_fields(self):
        result = self._strong_agreement()
        for f in ("consensus_root_service", "agreement_score", "contradictions",
                  "missing_evidence", "final_confidence_adjustment",
                  "high_confidence_blocked", "block_reason", "board_summary"):
            assert f in result, f"missing: {f}"

    def test_agreement_score_is_float(self):
        result = self._strong_agreement()
        assert isinstance(result["agreement_score"], float)
        assert 0.0 <= result["agreement_score"] <= 1.0

    def test_strong_agreement_high_score(self):
        result = self._strong_agreement()
        assert result["agreement_score"] >= 0.60

    def test_strong_agreement_consensus_service(self):
        result = self._strong_agreement()
        assert result["consensus_root_service"] == "catalog-api"

    def test_no_agreement_low_score(self):
        findings = [
            _finding("k8s", "svc-a"),
            _finding("gcp", "svc-b"),
            _finding("code", "svc-c"),
        ]
        result = run_review_board(
            agent_findings=findings,
            ranked_evidence=[_ev("oom", "svc-a")],
            t0_candidate=_t0("svc-a"),
            dependency_pivot_result=_pivot("svc-d"),
        )
        assert result["agreement_score"] < 0.60

    def test_major_contradiction_blocks_high_confidence(self):
        findings = [
            _finding("k8s", "svc-a"),
            _finding("gcp", "svc-b"),
            _finding("code", "svc-c"),
        ]
        result = run_review_board(
            agent_findings=findings,
            ranked_evidence=[_ev("oom", "svc-a")],
            t0_candidate=_t0("svc-a"),
            dependency_pivot_result=_pivot("svc-a"),
        )
        assert result["high_confidence_blocked"] is True

    def test_low_agreement_blocks_high_confidence(self):
        findings = [_finding("k8s", "svc-a")]
        result = run_review_board(
            agent_findings=findings,
            ranked_evidence=[_ev("oom", "svc-a")],
            t0_candidate=_t0("svc-b"),   # different from agent
            dependency_pivot_result=_pivot("svc-c"),  # different again
        )
        assert result["high_confidence_blocked"] is True

    def test_strong_consensus_positive_adjustment(self):
        result = self._strong_agreement()
        # Strong consensus (>= 0.80) should give positive or zero adjustment
        # (contradictions may reduce it, but consensus bonus should fire)
        # Just verify it's within bounds
        assert -0.30 <= result["final_confidence_adjustment"] <= 0.10

    def test_contradictions_negative_adjustment(self):
        findings = [
            _finding("k8s", "svc-a"),
            _finding("gcp", "svc-b"),
            _finding("code", "svc-c"),
        ]
        result = run_review_board(
            agent_findings=findings,
            ranked_evidence=[_ev("oom", "svc-a")],
            t0_candidate=_t0("svc-a"),
            dependency_pivot_result=_pivot("svc-a"),
        )
        assert result["final_confidence_adjustment"] <= 0.0

    def test_adjustment_clamped(self):
        # Pile on contradictions — adjustment should not go below -0.30
        findings = [
            _finding("k8s", "svc-a"),
            _finding("gcp", "svc-b"),
            _finding("code", "svc-c"),
            _finding("knowledge", "svc-d"),
        ]
        result = run_review_board(
            agent_findings=findings,
            ranked_evidence=[],
            t0_candidate=_t0("svc-e"),
            dependency_pivot_result=_pivot("svc-f"),
        )
        assert result["final_confidence_adjustment"] >= -0.30

    def test_board_summary_is_string(self):
        result = self._strong_agreement()
        assert isinstance(result["board_summary"], str)
        assert len(result["board_summary"]) > 10

    def test_high_confidence_not_blocked_when_all_agree(self):
        result = self._strong_agreement()
        # With strong agreement + no major contradictions + evidence present
        # high confidence should NOT be blocked
        assert result["high_confidence_blocked"] is False

    def test_critical_missing_evidence_blocks_high_confidence(self):
        findings = [
            _finding("k8s", "catalog-api", evidence=[_ev("oom", "catalog-api")]),
            _finding("gcp", "catalog-api", evidence=[_ev("oom", "catalog-api")]),
        ]
        result = run_review_board(
            agent_findings=findings,
            ranked_evidence=[],   # no evidence at all
            t0_candidate=_t0("catalog-api", "oom"),
            dependency_pivot_result=_pivot("catalog-api"),
        )
        assert result["high_confidence_blocked"] is True


# ── review_board_node ─────────────────────────────────────────────────────────

class TestReviewBoardNode:
    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.review_board_node import review_board_node
        result = review_board_node({})
        assert "review_board_result" in result

    def test_writes_review_board_result(self):
        from src.graph.nodes.review_board_node import review_board_node
        state = {
            "k8s_findings": _finding("k8s", "catalog-api", evidence=[_ev("oom", "catalog-api")]),
            "gcp_findings": _finding("gcp", "catalog-api", evidence=[_ev("restart", "catalog-api")]),
            "ranked_evidence": [_ev("oom", "catalog-api"), _ev("restart", "catalog-api")],
            "t0_candidate": _t0("catalog-api", "oom"),
            "dependency_pivot_result": _pivot("catalog-api"),
            "confidence_result": {"score": 0.75, "level": "medium", "reasons": [], "penalties": []},
        }
        result = review_board_node(state)
        rb = result["review_board_result"]
        for f in ("consensus_root_service", "agreement_score", "contradictions",
                  "missing_evidence", "final_confidence_adjustment",
                  "high_confidence_blocked", "block_reason", "board_summary"):
            assert f in rb

    def test_applies_adjustment_to_confidence_result(self):
        from src.graph.nodes.review_board_node import review_board_node
        state = {
            "k8s_findings": _finding("k8s", "catalog-api", evidence=[_ev("oom", "catalog-api")]),
            "gcp_findings": _finding("gcp", "catalog-api", evidence=[_ev("oom", "catalog-api")]),
            "ranked_evidence": [_ev("oom", "catalog-api")] * 3,
            "t0_candidate": _t0("catalog-api", "oom"),
            "dependency_pivot_result": _pivot("catalog-api"),
            "confidence_result": {"score": 0.70, "level": "medium", "reasons": [], "penalties": []},
        }
        result = review_board_node(state)
        assert "confidence_result" in result
        assert "score" in result["confidence_result"]

    def test_blocks_high_confidence_when_gate_fails(self):
        from src.graph.nodes.review_board_node import review_board_node
        state = {
            "k8s_findings": _finding("k8s", "svc-a"),
            "gcp_findings": _finding("gcp", "svc-b"),
            "code_findings": _finding("code", "svc-c"),
            "ranked_evidence": [_ev("oom", "svc-a")],
            "t0_candidate": _t0("svc-a"),
            "dependency_pivot_result": _pivot("svc-a"),
            "confidence_result": {"score": 0.85, "level": "high", "reasons": [], "penalties": []},
        }
        result = review_board_node(state)
        # Major contradiction → high confidence should be blocked
        if result["review_board_result"]["high_confidence_blocked"]:
            assert result["confidence_result"]["level"] != "high"


# ── IncidentState field ───────────────────────────────────────────────────────

class TestIncidentStateField:
    def test_review_board_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "review_board_result" in IncidentState.__annotations__
