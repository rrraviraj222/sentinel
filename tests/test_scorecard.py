"""
Tests for Production Step 16 — real incident scorecard.

Covers:
- Real incident directory structure (all required files exist)
- expected_rca.json schema (all required fields)
- Scorecard dataclass (total_score, passed)
- _load_incident() loads and merges all source files
- _score_intent() correct for all 3 incidents
- _score_evidence() returns 0-5 float
- _score_t0() correct for incidents with T0 signal
- _score_root_service() correct for incidents with root service
- _score_rca_quality() returns 0-5 float
- _build_improvements() returns list of strings
- score_incidents.run() returns 0 (all pass)
- Aggregate scorecard metrics
"""
import json
import pytest
from pathlib import Path

_REAL_DIR = Path("evaluation/real_incidents")
_INCIDENT_IDS = ["incident_001", "incident_002", "incident_003"]


# ── Directory structure ───────────────────────────────────────────────────────

class TestDirectoryStructure:
    def test_real_incidents_dir_exists(self):
        assert _REAL_DIR.exists()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_incident_dir_exists(self, incident_id):
        assert (_REAL_DIR / incident_id).is_dir()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_query_txt_exists(self, incident_id):
        assert (_REAL_DIR / incident_id / "query.txt").exists()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_expected_rca_json_exists(self, incident_id):
        assert (_REAL_DIR / incident_id / "expected_rca.json").exists()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_k8s_sample_exists(self, incident_id):
        assert (_REAL_DIR / incident_id / "k8s_sample.json").exists()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_gcp_logs_sample_exists(self, incident_id):
        assert (_REAL_DIR / incident_id / "gcp_logs_sample.json").exists()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_trace_sample_exists(self, incident_id):
        assert (_REAL_DIR / incident_id / "trace_sample.json").exists()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_code_change_sample_exists(self, incident_id):
        assert (_REAL_DIR / incident_id / "code_change_sample.json").exists()

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_knowledge_sample_exists(self, incident_id):
        assert (_REAL_DIR / incident_id / "knowledge_sample.json").exists()


# ── expected_rca.json schema ──────────────────────────────────────────────────

class TestExpectedRCASchema:
    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_required_fields_present(self, incident_id):
        data = json.loads((_REAL_DIR / incident_id / "expected_rca.json").read_text())
        for field in ("id", "expected_intent", "expected_causal_chain",
                      "expected_pivot_count", "scorecard_weights"):
            assert field in data, f"[{incident_id}] missing: {field}"

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_id_matches_directory(self, incident_id):
        data = json.loads((_REAL_DIR / incident_id / "expected_rca.json").read_text())
        assert data["id"] == incident_id

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_expected_intent_is_valid(self, incident_id):
        data = json.loads((_REAL_DIR / incident_id / "expected_rca.json").read_text())
        valid = {"FULL_INCIDENT", "K8S_ONLY", "GCP_ONLY", "CODE_ONLY", "KNOWLEDGE_ONLY", "GENERAL_CHAT"}
        assert data["expected_intent"] in valid

    @pytest.mark.parametrize("incident_id", _INCIDENT_IDS)
    def test_scorecard_weights_present(self, incident_id):
        data = json.loads((_REAL_DIR / incident_id / "expected_rca.json").read_text())
        weights = data.get("scorecard_weights") or {}
        for key in ("intent", "evidence_quality", "t0_detection", "root_service", "rca_quality"):
            assert key in weights, f"[{incident_id}] missing weight: {key}"

    def test_query_txt_is_non_empty(self):
        for iid in _INCIDENT_IDS:
            content = (_REAL_DIR / iid / "query.txt").read_text().strip()
            assert len(content) > 0, f"[{iid}] query.txt is empty"


# ── Scorecard dataclass ───────────────────────────────────────────────────────

class TestScorecardDataclass:
    def test_total_score_all_pass(self):
        from evaluation.score_incidents import Scorecard
        sc = Scorecard(
            incident_id="test", query="test",
            intent=True, evidence=5.0, t0=True,
            root_service=True, rca_quality=5.0,
        )
        assert sc.total_score >= 0.95
        assert sc.passed is True

    def test_total_score_all_fail(self):
        from evaluation.score_incidents import Scorecard
        sc = Scorecard(
            incident_id="test", query="test",
            intent=False, evidence=0.0, t0=False,
            root_service=False, rca_quality=0.0,
        )
        assert sc.total_score < 0.3
        assert sc.passed is False

    def test_total_score_na_dimensions_excluded(self):
        from evaluation.score_incidents import Scorecard
        # K8S_ONLY: t0 and root_service are N/A
        sc = Scorecard(
            incident_id="test", query="test",
            intent=True, evidence=3.0, t0=None,
            root_service=None, rca_quality=5.0,
        )
        assert 0.0 <= sc.total_score <= 1.0

    def test_passed_uses_threshold(self):
        from evaluation.score_incidents import Scorecard, _PASS_THRESHOLD
        sc = Scorecard(
            incident_id="test", query="test",
            intent=True, evidence=4.0, t0=True,
            root_service=True, rca_quality=4.0,
        )
        assert sc.passed == (sc.total_score >= _PASS_THRESHOLD)


# ── _load_incident() ──────────────────────────────────────────────────────────

class TestLoadIncident:
    def test_loads_query(self):
        from evaluation.score_incidents import _load_incident
        incident = _load_incident(_REAL_DIR / "incident_001")
        assert incident is not None
        assert "schedulering-service" in incident["query"]

    def test_merges_ranked_evidence_from_all_sources(self):
        from evaluation.score_incidents import _load_incident
        incident = _load_incident(_REAL_DIR / "incident_001")
        ranked = incident.get("ranked_evidence") or []
        sources = {ev.get("source") for ev in ranked}
        # Should have evidence from k8s, gcp, code, knowledge
        assert len(sources) >= 2

    def test_builds_timeline_from_timestamped_evidence(self):
        from evaluation.score_incidents import _load_incident
        incident = _load_incident(_REAL_DIR / "incident_001")
        timeline = incident.get("timeline") or []
        assert len(timeline) >= 1
        # Timeline should be sorted ascending
        timestamps = [t["timestamp"] for t in timeline]
        assert timestamps == sorted(timestamps)

    def test_builds_dependency_map_from_knowledge(self):
        from evaluation.score_incidents import _load_incident
        incident = _load_incident(_REAL_DIR / "incident_001")
        dep_map = incident.get("dependency_map") or {}
        edges = dep_map.get("edges") or []
        assert len(edges) >= 1

    def test_returns_none_for_missing_files(self, tmp_path):
        from evaluation.score_incidents import _load_incident
        result = _load_incident(tmp_path / "nonexistent")
        assert result is None


# ── _score_intent() ───────────────────────────────────────────────────────────

class TestScoreIntent:
    def test_incident_001_full_incident(self):
        from evaluation.score_incidents import _load_incident, _score_intent
        incident = _load_incident(_REAL_DIR / "incident_001")
        passed, expected, predicted = _score_intent(incident)
        assert passed is True
        assert expected == "FULL_INCIDENT"

    def test_incident_002_full_incident(self):
        from evaluation.score_incidents import _load_incident, _score_intent
        incident = _load_incident(_REAL_DIR / "incident_002")
        passed, expected, predicted = _score_intent(incident)
        assert passed is True

    def test_incident_003_k8s_only(self):
        from evaluation.score_incidents import _load_incident, _score_intent
        incident = _load_incident(_REAL_DIR / "incident_003")
        passed, expected, predicted = _score_intent(incident)
        assert passed is True
        assert expected == "K8S_ONLY"


# ── _score_evidence() ─────────────────────────────────────────────────────────

class TestScoreEvidence:
    def test_returns_float_0_to_5(self):
        from evaluation.score_incidents import _load_incident, _score_evidence
        for iid in _INCIDENT_IDS:
            incident = _load_incident(_REAL_DIR / iid)
            score, notes = _score_evidence(incident)
            assert 0.0 <= score <= 5.0, f"[{iid}] score out of range: {score}"

    def test_incident_001_has_good_evidence(self):
        from evaluation.score_incidents import _load_incident, _score_evidence
        incident = _load_incident(_REAL_DIR / "incident_001")
        score, _ = _score_evidence(incident)
        assert score >= 3.0  # OOM evidence should score well

    def test_notes_is_list(self):
        from evaluation.score_incidents import _load_incident, _score_evidence
        incident = _load_incident(_REAL_DIR / "incident_001")
        _, notes = _score_evidence(incident)
        assert isinstance(notes, list)


# ── _score_t0() ───────────────────────────────────────────────────────────────

class TestScoreT0:
    def test_incident_001_t0_oom(self):
        from evaluation.score_incidents import _load_incident, _score_t0
        incident = _load_incident(_REAL_DIR / "incident_001")
        passed, expected, predicted = _score_t0(incident)
        assert passed is True
        assert expected == "oom"

    def test_incident_002_t0_deployment(self):
        from evaluation.score_incidents import _load_incident, _score_t0
        incident = _load_incident(_REAL_DIR / "incident_002")
        passed, expected, predicted = _score_t0(incident)
        assert passed is True
        assert expected == "deployment"

    def test_incident_003_t0_na(self):
        from evaluation.score_incidents import _load_incident, _score_t0
        incident = _load_incident(_REAL_DIR / "incident_003")
        passed, expected, predicted = _score_t0(incident)
        assert passed is None  # N/A
        assert expected is None


# ── _score_root_service() ─────────────────────────────────────────────────────

class TestScoreRootService:
    def test_incident_001_root_pdp_api(self):
        from evaluation.score_incidents import _load_incident, _score_root_service
        incident = _load_incident(_REAL_DIR / "incident_001")
        passed, expected, predicted = _score_root_service(incident)
        assert passed is True
        assert expected == "catalog-api"

    def test_incident_002_root_inventory_api(self):
        from evaluation.score_incidents import _load_incident, _score_root_service
        incident = _load_incident(_REAL_DIR / "incident_002")
        passed, expected, predicted = _score_root_service(incident)
        assert passed is True

    def test_incident_003_root_na(self):
        from evaluation.score_incidents import _load_incident, _score_root_service
        incident = _load_incident(_REAL_DIR / "incident_003")
        passed, expected, predicted = _score_root_service(incident)
        assert passed is None  # N/A


# ── _score_rca_quality() ──────────────────────────────────────────────────────

class TestScoreRCAQuality:
    def test_returns_float_0_to_5(self):
        from evaluation.score_incidents import _load_incident, _score_rca_quality
        for iid in ("incident_001", "incident_002"):
            incident = _load_incident(_REAL_DIR / iid)
            score, notes = _score_rca_quality(incident)
            assert 0.0 <= score <= 5.0

    def test_incident_001_high_quality(self):
        from evaluation.score_incidents import _load_incident, _score_rca_quality
        incident = _load_incident(_REAL_DIR / "incident_001")
        score, _ = _score_rca_quality(incident)
        assert score >= 4.0

    def test_incident_003_na_returns_5(self):
        from evaluation.score_incidents import _load_incident, _score_rca_quality
        incident = _load_incident(_REAL_DIR / "incident_003")
        score, notes = _score_rca_quality(incident)
        assert score == 5.0  # N/A for K8S_ONLY
        assert "N/A" in notes[0]


# ── _build_improvements() ─────────────────────────────────────────────────────

class TestBuildImprovements:
    def test_returns_list(self):
        from evaluation.score_incidents import Scorecard, _build_improvements, _load_incident
        incident = _load_incident(_REAL_DIR / "incident_001")
        sc = Scorecard(incident_id="test", query="test",
                       intent=True, evidence=5.0, t0=True,
                       root_service=True, rca_quality=5.0)
        improvements = _build_improvements(sc, incident)
        assert isinstance(improvements, list)

    def test_no_improvements_when_all_pass(self):
        from evaluation.score_incidents import Scorecard, _build_improvements, _load_incident
        incident = _load_incident(_REAL_DIR / "incident_001")
        sc = Scorecard(incident_id="test", query="test",
                       intent=True, evidence=5.0, t0=True,
                       root_service=True, rca_quality=5.0)
        improvements = _build_improvements(sc, incident)
        assert len(improvements) == 0

    def test_improvement_when_intent_fails(self):
        from evaluation.score_incidents import Scorecard, _build_improvements, _load_incident
        incident = _load_incident(_REAL_DIR / "incident_001")
        sc = Scorecard(incident_id="test", query="test",
                       intent=False, evidence=5.0, t0=True,
                       root_service=True, rca_quality=5.0)
        improvements = _build_improvements(sc, incident)
        assert any("intent" in imp.lower() or "router" in imp.lower() for imp in improvements)


# ── run() aggregate ───────────────────────────────────────────────────────────

class TestRunAggregate:
    def test_run_returns_0_all_pass(self):
        from evaluation.score_incidents import run
        result = run(verbose=False)
        assert result == 0

    def test_run_with_specific_dir(self):
        from evaluation.score_incidents import run
        result = run(incident_dirs=[str(_REAL_DIR / "incident_001")], verbose=False)
        assert result == 0
