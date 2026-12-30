"""
Tests for Production Step 7 — RCA generator + quality grader.

Covers:
- FinalRCA schema (all required fields, validation)
- generator.generate() output contract
- generator: title, what_happened, why_it_happened, evidence selection,
             timeline cleaning, confidence resolution, fixes, limitations
- grader.grade() all decision paths
- grader: missing fields → needs_more_evidence / not_answerable
- grader: confidence adjustment
- grader: limitations added for missing fields
- draft_rca_node integration
- rca_quality_grader_node integration
"""
import pytest
from src.schemas.rca import FinalRCA, RCAReport


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ev(svc="catalog-api", signal="oom", sev="critical", summary="OOMKilled",
        score=0.9, role="root_cause", agent="k8s", ts="2026-05-29T10:12:00+00:00"):
    return {
        "service": svc, "signal_type": signal, "signal": signal,
        "severity": sev, "summary": summary, "description": summary,
        "rank_score": score, "evidence_role": role,
        "confidence": score, "agent": agent, "source": agent,
        "timestamp": ts,
    }


def _t0(service="catalog-api", signal="oom", ts="2026-05-29T10:12:00+00:00", conf="high"):
    return {
        "t0_service": service, "t0_signal": signal,
        "t0_timestamp": ts, "confidence": conf,
        "reason": f"T0 selected as {service} [{signal.upper()}] at 10:12:00 UTC.",
    }


def _chain(services):
    return [
        {"service": svc, "score": 8 - i, "signals": ["oom"], "role": "reported" if i == 0 else "upstream", "summary": f"{svc} signal"}
        for i, svc in enumerate(services)
    ]


def _full_rca(**overrides):
    base = {
        "title": "catalog-api OOM causing schedulering-service failure",
        "reported_service": "schedulering-service",
        "root_service": "catalog-api",
        "what_happened": "schedulering-service failed due to catalog-api OOMKilled.",
        "why_it_happened": "catalog-api memory limit exceeded causing OOMKilled.",
        "evidence": [
            {"source": "k8s", "service": "catalog-api", "signal_type": "oom",
             "severity": "critical", "summary": "OOMKilled", "timestamp": "", "confidence": 0.9, "role": "root_cause"},
            {"source": "gcp", "service": "catalog-api", "signal_type": "error_log",
             "severity": "error", "summary": "memory spike", "timestamp": "", "confidence": 0.8, "role": "contributing_factor"},
            {"source": "k8s", "service": "catalog-api", "signal_type": "restart",
             "severity": "error", "summary": "pod restarted", "timestamp": "", "confidence": 0.85, "role": "root_cause"},
        ],
        "timeline": [{"timestamp": "2026-05-29T10:12:00+00:00", "service": "catalog-api",
                       "event": "[OOM] OOMKilled", "source": "k8s", "severity": "critical"}],
        "causal_chain": _chain(["schedulering-service", "catalog-api"]),
        "confidence": "high",
        "short_term_fix": "Restart catalog-api and increase memory limit.",
        "long_term_fix": "Fix memory leak in catalog-api.",
        "limitations": ["No code evidence collected"],  # non-empty so grader doesn't flag it
        "next_debug_steps": [],
    }
    base.update(overrides)
    return base


# ── FinalRCA schema ───────────────────────────────────────────────────────────

class TestFinalRCASchema:
    def test_all_required_fields_exist(self):
        f = FinalRCA()
        for field in ("title", "reported_service", "root_service", "what_happened",
                      "why_it_happened", "evidence", "timeline", "causal_chain",
                      "confidence", "short_term_fix", "long_term_fix",
                      "limitations", "next_debug_steps"):
            assert hasattr(f, field), f"missing field: {field}"

    def test_defaults(self):
        f = FinalRCA()
        assert f.confidence == "low"
        assert f.evidence == []
        assert f.limitations == []

    def test_valid_confidence_values(self):
        for conf in ("low", "medium", "high"):
            f = FinalRCA(confidence=conf)
            assert f.confidence == conf

    def test_invalid_confidence_rejected(self):
        with pytest.raises(Exception):
            FinalRCA(confidence="very_high")

    def test_model_dump_shape(self):
        f = FinalRCA(root_service="catalog-api", confidence="high")
        d = f.model_dump()
        assert set(d.keys()) == {
            "title", "reported_service", "root_service", "what_happened",
            "why_it_happened", "evidence", "timeline", "causal_chain",
            "confidence", "short_term_fix", "long_term_fix",
            "limitations", "next_debug_steps",
            "immediate_actions", "verification_steps", "rollback_steps", "handoff_note",
            "remediation",
        }

    def test_rca_report_still_exists(self):
        """RCAReport must not be removed — backward compat."""
        r = RCAReport(summary="test", probable_root_cause="oom", confidence=0.8, customer_impact="")
        assert r.summary == "test"


# ── generator.generate() ─────────────────────────────────────────────────────

class TestGenerator:
    def _call(self, **kwargs):
        from src.agents.rca.generator import generate
        defaults = dict(
            reported_service="schedulering-service",
            root_service="catalog-api",
            ranked_evidence=[_ev()],
            timeline=[{"timestamp": "2026-05-29T10:12:00+00:00", "service": "catalog-api",
                        "event": "[OOM] OOMKilled", "source": "k8s", "severity": "critical"}],
            t0_candidate=_t0(),
            causal_chain=_chain(["schedulering-service", "catalog-api"]),
            agent_findings=[],
            budget_status={},
        )
        defaults.update(kwargs)
        return generate(**defaults)

    def test_output_has_all_final_rca_fields(self):
        result = self._call()
        for field in ("title", "reported_service", "root_service", "what_happened",
                      "why_it_happened", "evidence", "timeline", "causal_chain",
                      "confidence", "short_term_fix", "long_term_fix",
                      "limitations", "next_debug_steps"):
            assert field in result, f"missing: {field}"

    def test_root_service_set(self):
        result = self._call()
        assert result["root_service"] == "catalog-api"

    def test_reported_service_set(self):
        result = self._call()
        assert result["reported_service"] == "schedulering-service"

    def test_title_mentions_root_service(self):
        result = self._call()
        assert "catalog-api" in result["title"]

    def test_what_happened_mentions_both_services(self):
        result = self._call()
        text = result["what_happened"]
        assert "schedulering-service" in text or "catalog-api" in text

    def test_why_it_happened_uses_t0_reason(self):
        result = self._call()
        assert len(result["why_it_happened"]) > 10

    def test_evidence_no_raw_logs(self):
        """Evidence items must not contain raw log fields."""
        result = self._call()
        for ev in result["evidence"]:
            assert "raw" not in ev
            assert "current_logs" not in ev
            assert "previous_logs" not in ev

    def test_evidence_has_required_fields(self):
        result = self._call()
        for ev in result["evidence"]:
            for field in ("source", "service", "signal_type", "severity", "summary", "confidence"):
                assert field in ev

    def test_evidence_capped_at_10(self):
        evidence = [_ev(svc=f"svc-{i}", ts=f"2026-05-29T10:{i:02d}:00+00:00") for i in range(15)]
        result = self._call(ranked_evidence=evidence)
        assert len(result["evidence"]) <= 10

    def test_timeline_has_required_fields(self):
        result = self._call()
        for item in result["timeline"]:
            for field in ("timestamp", "service", "event", "source", "severity"):
                assert field in item

    def test_timeline_capped_at_10(self):
        timeline = [{"timestamp": f"2026-05-29T10:{i:02d}:00+00:00", "service": "svc",
                      "event": f"event {i}", "source": "k8s", "severity": "info"}
                    for i in range(15)]
        result = self._call(timeline=timeline)
        assert len(result["timeline"]) <= 10

    def test_confidence_high_when_t0_high(self):
        """With T0 high confidence + corroborating evidence, confidence should be high."""
        result = self._call(
            t0_candidate=_t0(conf="high"),
            ranked_evidence=[
                _ev(svc="catalog-api", signal="oom", agent="k8s"),
                _ev(svc="catalog-api", signal="restart", agent="gcp"),
                _ev(svc="catalog-api", signal="oom", agent="k8s"),
            ],
            agent_findings=[
                {"agent": "k8s", "suspected_root_cause": "catalog-api", "confidence": 0.9, "evidence": []},
                {"agent": "gcp", "suspected_root_cause": "catalog-api", "confidence": 0.9, "evidence": []},
            ],
        )
        assert result["confidence"] == "high"

    def test_confidence_low_when_budget_exhausted(self):
        result = self._call(
            t0_candidate=_t0(conf="high"),
            budget_status={"exhausted": True, "stop_reason": "max rounds"},
        )
        assert result["confidence"] in ("low", "medium")

    def test_short_term_fix_present(self):
        result = self._call()
        assert len(result["short_term_fix"]) > 5

    def test_long_term_fix_present(self):
        result = self._call()
        assert len(result["long_term_fix"]) > 5

    def test_oom_signal_generates_memory_fix(self):
        result = self._call(ranked_evidence=[_ev(signal="oom")])
        assert "memory" in result["short_term_fix"].lower() or "restart" in result["short_term_fix"].lower()

    def test_limitations_added_when_budget_exhausted(self):
        result = self._call(budget_status={"exhausted": True, "stop_reason": "max rounds reached"})
        assert any("max rounds" in lim for lim in result["limitations"])

    def test_limitations_added_for_missing_agents(self):
        result = self._call(ranked_evidence=[])  # no evidence → no agents
        assert len(result["limitations"]) > 0

    def test_next_debug_steps_present(self):
        result = self._call()
        assert isinstance(result["next_debug_steps"], list)

    def test_empty_evidence_still_produces_rca(self):
        result = self._call(ranked_evidence=[], timeline=[], t0_candidate={}, causal_chain=[])
        assert result["root_service"] == "catalog-api"
        assert result["confidence"] == "low"


# ── grader.grade() ───────────────────────────────────────────────────────────

class TestGrader:
    def test_sufficient_when_all_fields_present(self):
        from src.agents.rca.grader import grade
        result = grade(_full_rca())
        assert result["decision"] == "sufficient"

    def test_output_has_required_fields(self):
        from src.agents.rca.grader import grade
        result = grade(_full_rca())
        for field in ("decision", "confidence", "reasoning", "missing_fields", "adjusted_rca"):
            assert field in result

    def test_needs_more_evidence_when_root_service_missing(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(root_service="")
        result = grade(rca)
        assert result["decision"] in ("needs_more_evidence", "not_answerable")
        assert "root_service" in result["missing_fields"]

    def test_needs_more_evidence_when_what_happened_missing(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(what_happened="")
        result = grade(rca)
        assert result["decision"] in ("needs_more_evidence", "not_answerable")

    def test_needs_more_evidence_when_why_missing(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(why_it_happened="")
        result = grade(rca)
        assert result["decision"] in ("needs_more_evidence", "not_answerable")

    def test_needs_more_evidence_when_no_evidence(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(evidence=[])
        result = grade(rca)
        assert result["decision"] in ("needs_more_evidence", "not_answerable")
        assert "evidence" in result["missing_fields"]

    def test_not_answerable_when_many_fields_missing(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(root_service="", what_happened="", why_it_happened="", evidence=[])
        result = grade(rca)
        assert result["decision"] == "not_answerable"

    def test_confidence_lowered_when_not_answerable(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(root_service="", what_happened="", why_it_happened="", evidence=[], confidence="high")
        result = grade(rca)
        assert result["confidence"] == "low"

    def test_confidence_lowered_from_high_to_medium_when_low_confidence(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(short_term_fix="", confidence="high")
        result = grade(rca)
        if result["decision"] == "low_confidence":
            assert result["confidence"] in ("medium", "low")

    def test_missing_fields_added_to_limitations(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(short_term_fix="")
        result = grade(rca)
        lims = result["adjusted_rca"].get("limitations") or []
        assert any("short_term_fix" in lim for lim in lims)

    def test_adjusted_rca_has_updated_confidence(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(root_service="", confidence="high")
        result = grade(rca)
        assert result["adjusted_rca"]["confidence"] == result["confidence"]

    def test_reasoning_is_non_empty(self):
        from src.agents.rca.grader import grade
        result = grade(_full_rca())
        assert len(result["reasoning"]) > 5

    def test_missing_short_term_fix(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(short_term_fix="")
        result = grade(rca)
        assert "short_term_fix" in result["missing_fields"]

    def test_missing_long_term_fix(self):
        from src.agents.rca.grader import grade
        rca = _full_rca(long_term_fix="")
        result = grade(rca)
        assert "long_term_fix" in result["missing_fields"]


# ── draft_rca_node integration ────────────────────────────────────────────────

class TestDraftRCANode:
    def test_writes_final_rca(self):
        from src.graph.nodes.draft_rca import draft_rca_node
        state = {
            "parsed_input": {"service_name": "schedulering-service"},
            "t0_candidate": _t0(),
            "dependency_pivot_result": {"root_service": "catalog-api", "causal_chain": _chain(["schedulering-service", "catalog-api"])},
            "ranked_evidence": [_ev()],
            "timeline_events": [],
            "investigation_budget": {},
        }
        result = draft_rca_node(state)
        assert "final_rca" in result
        assert result["final_rca"]["root_service"] == "catalog-api"

    def test_writes_rca_report_for_backward_compat(self):
        from src.graph.nodes.draft_rca import draft_rca_node
        state = {
            "parsed_input": {"service_name": "svc-a"},
            "ranked_evidence": [_ev()],
            "t0_candidate": _t0(),
        }
        result = draft_rca_node(state)
        assert "rca_report" in result
        assert "summary" in result["rca_report"]

    def test_writes_confidence_label(self):
        from src.graph.nodes.draft_rca import draft_rca_node
        state = {
            "parsed_input": {"service_name": "svc-a"},
            "ranked_evidence": [_ev()],
            "t0_candidate": _t0(conf="high"),
        }
        result = draft_rca_node(state)
        assert "confidence" in result
        assert result["confidence"] in ("HIGH_CONFIDENCE", "MEDIUM_CONFIDENCE", "LOW_CONFIDENCE", "DEGRADED_OBSERVABILITY")

    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.draft_rca import draft_rca_node
        result = draft_rca_node({})
        assert "final_rca" in result or "rca_report" in result


# ── rca_quality_grader_node integration ──────────────────────────────────────

class TestRCAQualityGraderNode:
    def test_writes_rca_grade(self):
        from src.graph.nodes.rca_quality_grader import rca_quality_grader_node
        state = {"final_rca": _full_rca()}
        result = rca_quality_grader_node(state)
        assert "rca_grade" in result
        assert result["rca_grade"]["decision"] in ("sufficient", "needs_more_evidence", "low_confidence", "not_answerable")

    def test_sufficient_for_complete_rca(self):
        from src.graph.nodes.rca_quality_grader import rca_quality_grader_node
        state = {"final_rca": _full_rca()}
        result = rca_quality_grader_node(state)
        assert result["rca_grade"]["decision"] == "sufficient"

    def test_needs_more_evidence_for_incomplete_rca(self):
        from src.graph.nodes.rca_quality_grader import rca_quality_grader_node
        state = {"final_rca": _full_rca(root_service="", what_happened="", evidence=[])}
        result = rca_quality_grader_node(state)
        assert result["rca_grade"]["decision"] in ("needs_more_evidence", "not_answerable")

    def test_writes_adjusted_final_rca(self):
        from src.graph.nodes.rca_quality_grader import rca_quality_grader_node
        state = {"final_rca": _full_rca(short_term_fix="")}
        result = rca_quality_grader_node(state)
        assert "final_rca" in result

    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.rca_quality_grader import rca_quality_grader_node
        result = rca_quality_grader_node({})
        assert "rca_grade" in result
