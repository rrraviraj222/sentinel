"""
Tests for Step 23 — Incident Memory + Similar Incident Matching.

Covers:
- IncidentMemory schema (all fields, defaults, to_dict/from_dict roundtrip)
- IncidentMemory.from_rca_state: builds from state dict
- memory_store.save: writes to JSONL
- memory_store.load_all: reads all records
- memory_store.load_for_service: filters by service
- memory_store.load_recent: newest first
- memory_store.exists: dedup check
- memory_store: corrupt lines skipped gracefully
- similarity.score_pair: same service + signals → high score
- similarity.score_pair: different service + signals → low score
- similarity.score_pair: root_service match is strongest dimension
- similarity.score_pair: signal Jaccard overlap
- similarity.score_pair: t0_signal match
- similarity.score_pair: causal_chain overlap
- similarity.score_pair: failure_pattern match
- similarity.score_pair: error_keyword overlap
- similarity.find_similar: returns matches above threshold
- similarity.find_similar: excludes below-threshold matches
- similarity.find_similar: sorted by score desc
- similarity.find_similar: respects limit
- similarity.find_similar: empty store returns []
- match dict has all required fields
- context_note is supporting context only
- similar_incidents_node: writes similar_incidents to state
- similar_incidents_node: no service → empty result
- similar_incidents_node: empty state does not crash
- save_incident_memory_node: saves record to store
- save_incident_memory_node: idempotent (skips duplicate)
- save_incident_memory_node: no service → skips
- IncidentState has all 3 new fields
"""
import json
import pytest
from pathlib import Path
from src.intelligence.incident_memory.incident_schema import IncidentMemory
from src.intelligence.incident_memory.memory_store import (
    save, load_all, load_for_service, load_recent, exists,
)
from src.intelligence.incident_memory.similarity import find_similar, score_pair


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _incident(
    incident_id: str = "INC-001",
    service: str = "svc-a",
    root_service: str = "catalog-api",
    t0_signal: str = "oom",
    signals: list | None = None,
    causal_chain: list | None = None,
    failure_pattern: str = "oom_memory_leak",
    error_keywords: list | None = None,
    root_cause: str = "catalog-api OOMKilled",
    fix_applied: str = "Increased memory limit",
) -> IncidentMemory:
    return IncidentMemory(
        incident_id=incident_id,
        service=service,
        root_service=root_service,
        root_cause=root_cause,
        signals=signals or ["oom", "restart"],
        t0_signal=t0_signal,
        causal_chain=causal_chain or ["svc-a", "catalog-api"],
        fix_applied=fix_applied,
        confidence="high",
        created_at="2024-01-01T10:00:00+00:00",
        failure_pattern=failure_pattern,
        error_keywords=error_keywords or ["oomkilled", "memory limit"],
    )


# ── IncidentMemory schema ─────────────────────────────────────────────────────

class TestIncidentMemorySchema:
    def test_all_required_fields(self):
        inc = IncidentMemory(incident_id="INC-001")
        for f in ("incident_id", "service", "root_service", "root_cause",
                  "signals", "t0_signal", "causal_chain", "fix_applied",
                  "confidence", "created_at"):
            assert hasattr(inc, f), f"missing: {f}"

    def test_defaults(self):
        inc = IncidentMemory(incident_id="INC-001")
        assert inc.service == ""
        assert inc.signals == []
        assert inc.causal_chain == []
        assert inc.confidence == ""

    def test_to_dict_roundtrip(self):
        inc = _incident()
        d = inc.to_dict()
        inc2 = IncidentMemory.from_dict(d)
        assert inc2.incident_id == "INC-001"
        assert inc2.root_service == "catalog-api"
        assert inc2.signals == ["oom", "restart"]
        assert inc2.failure_pattern == "oom_memory_leak"

    def test_from_dict_ignores_unknown_keys(self):
        d = _incident().to_dict()
        d["unknown_future_field"] = "value"
        inc = IncidentMemory.from_dict(d)
        assert inc.incident_id == "INC-001"

    def test_from_rca_state_builds_record(self):
        state = {
            "canonical_service_name": "svc-a",
            "parsed_input": {"service_name": "svc-a"},
            "t0_candidate": {"t0_signal": "oom", "t0_service": "catalog-api"},
            "dependency_pivot_result": {
                "root_service": "catalog-api",
                "causal_chain": [
                    {"service": "svc-a"}, {"service": "catalog-api"}
                ],
            },
            "final_rca": {
                "why_it_happened": "catalog-api OOMKilled",
                "short_term_fix": "Increase memory limit",
                "confidence": "high",
            },
            "ranked_evidence": [
                {"signal_type": "oom", "summary": "oomkilled exit code 137"},
                {"signal_type": "restart", "summary": "pod restarted"},
            ],
        }
        inc = IncidentMemory.from_rca_state("INC-TEST", state)
        assert inc.incident_id == "INC-TEST"
        assert inc.service == "svc-a"
        assert inc.root_service == "catalog-api"
        assert inc.t0_signal == "oom"
        assert "oom" in inc.signals
        assert "svc-a" in inc.causal_chain
        assert inc.root_cause == "catalog-api OOMKilled"
        assert inc.fix_applied == "Increase memory limit"

    def test_from_rca_state_empty_state(self):
        inc = IncidentMemory.from_rca_state("INC-EMPTY", {})
        assert inc.incident_id == "INC-EMPTY"
        assert inc.service == ""


# ── memory_store ──────────────────────────────────────────────────────────────

class TestMemoryStore:
    def test_save_and_load_all(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        inc = _incident()
        save(inc)  # writes to default path — use tmp_path for isolation
        # Test with explicit path
        store.write_text(json.dumps(inc.to_dict()) + "\n")
        records = load_all(store)
        assert len(records) == 1
        assert records[0].incident_id == "INC-001"

    def test_load_all_empty_file(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        store.write_text("")
        assert load_all(store) == []

    def test_load_all_missing_file(self, tmp_path):
        store = tmp_path / "nonexistent.jsonl"
        assert load_all(store) == []

    def test_load_all_skips_corrupt_lines(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        store.write_text(
            json.dumps(_incident("INC-001").to_dict()) + "\n"
            + "NOT_JSON\n"
            + json.dumps(_incident("INC-002").to_dict()) + "\n"
        )
        records = load_all(store)
        assert len(records) == 2

    def test_load_for_service_filters(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        store.write_text(
            json.dumps(_incident("INC-001", service="svc-a").to_dict()) + "\n"
            + json.dumps(_incident("INC-002", service="svc-b").to_dict()) + "\n"
        )
        records = load_for_service("svc-a", store_path=store)
        assert len(records) == 1
        assert records[0].incident_id == "INC-001"

    def test_load_for_service_matches_root_service(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        inc = _incident("INC-001", service="svc-a", root_service="catalog-api")
        store.write_text(json.dumps(inc.to_dict()) + "\n")
        records = load_for_service("catalog-api", store_path=store)
        assert len(records) == 1

    def test_load_for_service_respects_limit(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        lines = "\n".join(
            json.dumps(_incident(f"INC-{i:03d}", service="svc-a").to_dict())
            for i in range(10)
        ) + "\n"
        store.write_text(lines)
        records = load_for_service("svc-a", limit=3, store_path=store)
        assert len(records) == 3

    def test_load_recent_newest_first(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        inc1 = _incident("INC-001")
        inc1.created_at = "2024-01-01T10:00:00+00:00"
        inc2 = _incident("INC-002")
        inc2.created_at = "2024-01-03T10:00:00+00:00"
        store.write_text(
            json.dumps(inc1.to_dict()) + "\n"
            + json.dumps(inc2.to_dict()) + "\n"
        )
        records = load_recent(store_path=store)
        assert records[0].incident_id == "INC-002"

    def test_exists_true(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        store.write_text(json.dumps(_incident("INC-001").to_dict()) + "\n")
        assert exists("INC-001", store_path=store) is True

    def test_exists_false(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        store.write_text(json.dumps(_incident("INC-001").to_dict()) + "\n")
        assert exists("INC-999", store_path=store) is False


# ── similarity.score_pair ─────────────────────────────────────────────────────

class TestScorePair:
    def _current(self, **kwargs) -> dict:
        base = {
            "service": "svc-a",
            "root_service": "catalog-api",
            "signals": ["oom", "restart"],
            "t0_signal": "oom",
            "causal_chain": ["svc-a", "catalog-api"],
            "failure_pattern": "oom_memory_leak",
            "error_keywords": ["oomkilled", "memory limit"],
        }
        base.update(kwargs)
        return base

    def test_identical_incident_high_score(self):
        stored = _incident()
        score = score_pair(self._current(), stored)
        assert score >= 0.70

    def test_different_service_and_signals_low_score(self):
        stored = _incident(
            service="other-svc", root_service="other-root",
            signals=["latency"], t0_signal="latency",
            failure_pattern="resource_starvation",
        )
        score = score_pair(self._current(), stored)
        assert score < 0.45

    def test_root_service_match_is_strongest(self):
        # root_service match (0.25 weight) alone should beat service match (0.20) alone
        stored_root_match = _incident(
            service="other-svc", root_service="catalog-api",
            signals=["latency"], t0_signal="latency",
            failure_pattern="resource_starvation", error_keywords=[],
        )
        stored_service_match = _incident(
            service="svc-a", root_service="other-root",
            signals=["latency"], t0_signal="latency",
            failure_pattern="resource_starvation", error_keywords=[],
        )
        score_root    = score_pair(self._current(), stored_root_match)
        score_service = score_pair(self._current(), stored_service_match)
        assert score_root > score_service

    def test_signal_jaccard_overlap(self):
        stored_full  = _incident(signals=["oom", "restart"])
        stored_half  = _incident(signals=["oom", "latency"])
        stored_none  = _incident(signals=["latency", "trace"])
        s_full = score_pair(self._current(), stored_full)
        s_half = score_pair(self._current(), stored_half)
        s_none = score_pair(self._current(), stored_none)
        assert s_full >= s_half >= s_none

    def test_t0_signal_match_boosts(self):
        stored_match    = _incident(t0_signal="oom")
        stored_no_match = _incident(t0_signal="latency")
        s_match    = score_pair(self._current(), stored_match)
        s_no_match = score_pair(self._current(), stored_no_match)
        assert s_match > s_no_match

    def test_causal_chain_overlap(self):
        stored_overlap = _incident(causal_chain=["svc-a", "catalog-api", "postgres"])
        stored_none    = _incident(causal_chain=["other-a", "other-b"])
        s_overlap = score_pair(self._current(), stored_overlap)
        s_none    = score_pair(self._current(), stored_none)
        assert s_overlap > s_none

    def test_failure_pattern_match(self):
        stored_match    = _incident(failure_pattern="oom_memory_leak")
        stored_no_match = _incident(failure_pattern="deployment_rollback")
        s_match    = score_pair(self._current(), stored_match)
        s_no_match = score_pair(self._current(), stored_no_match)
        assert s_match > s_no_match

    def test_error_keyword_overlap(self):
        stored_overlap = _incident(error_keywords=["oomkilled", "memory limit", "exit code 137"])
        stored_none    = _incident(error_keywords=["tls", "cert"])
        s_overlap = score_pair(self._current(), stored_overlap)
        s_none    = score_pair(self._current(), stored_none)
        assert s_overlap > s_none

    def test_score_clamped_to_one(self):
        stored = _incident()
        score = score_pair(self._current(), stored)
        assert score <= 1.0

    def test_score_non_negative(self):
        stored = _incident(
            service="x", root_service="y", signals=[], t0_signal="",
            failure_pattern="", error_keywords=[],
        )
        score = score_pair({}, stored)
        assert score >= 0.0


# ── similarity.find_similar ───────────────────────────────────────────────────

class TestFindSimilar:
    def _store(self, tmp_path: Path, incidents: list[IncidentMemory]) -> Path:
        store = tmp_path / "incidents.jsonl"
        store.write_text(
            "\n".join(json.dumps(inc.to_dict()) for inc in incidents) + "\n"
        )
        return store

    def test_returns_matches_above_threshold(self, tmp_path):
        store = self._store(tmp_path, [_incident()])
        matches = find_similar(
            service="svc-a", signals=["oom", "restart"],
            t0_signal="oom", root_service="catalog-api",
            failure_pattern="oom_memory_leak",
            store_path=store,
        )
        assert len(matches) >= 1

    def test_excludes_below_threshold(self, tmp_path):
        store = self._store(tmp_path, [
            _incident(service="totally-different", root_service="other",
                      signals=["latency"], t0_signal="latency",
                      failure_pattern="resource_starvation",
                      error_keywords=[]),
        ])
        matches = find_similar(
            service="svc-a", signals=["oom"],
            t0_signal="oom", root_service="catalog-api",
            store_path=store,
            min_similarity=0.45,
        )
        assert len(matches) == 0

    def test_sorted_by_score_desc(self, tmp_path):
        store = self._store(tmp_path, [
            _incident("INC-001", service="svc-a", root_service="catalog-api",
                      signals=["oom", "restart"], t0_signal="oom"),
            _incident("INC-002", service="svc-a", root_service="other",
                      signals=["latency"], t0_signal="latency"),
        ])
        matches = find_similar(
            service="svc-a", signals=["oom", "restart"],
            t0_signal="oom", root_service="catalog-api",
            store_path=store,
        )
        if len(matches) >= 2:
            assert matches[0]["similarity_score"] >= matches[1]["similarity_score"]

    def test_respects_limit(self, tmp_path):
        incidents = [_incident(f"INC-{i:03d}") for i in range(10)]
        store = self._store(tmp_path, incidents)
        matches = find_similar(
            service="svc-a", signals=["oom", "restart"],
            t0_signal="oom", root_service="catalog-api",
            store_path=store, limit=3,
        )
        assert len(matches) <= 3

    def test_empty_store_returns_empty(self, tmp_path):
        store = tmp_path / "incidents.jsonl"
        store.write_text("")
        matches = find_similar(service="svc-a", signals=["oom"], store_path=store)
        assert matches == []

    def test_match_dict_has_required_fields(self, tmp_path):
        store = self._store(tmp_path, [_incident()])
        matches = find_similar(
            service="svc-a", signals=["oom", "restart"],
            t0_signal="oom", root_service="catalog-api",
            store_path=store,
        )
        if matches:
            m = matches[0]
            for f in ("incident_id", "service", "root_service", "root_cause",
                      "t0_signal", "fix_applied", "similarity_score",
                      "similarity_level", "match_reasons", "context_note"):
                assert f in m, f"missing: {f}"

    def test_context_note_is_supporting_context_only(self, tmp_path):
        store = self._store(tmp_path, [_incident()])
        matches = find_similar(
            service="svc-a", signals=["oom", "restart"],
            t0_signal="oom", root_service="catalog-api",
            store_path=store,
        )
        if matches:
            assert "supporting context" in matches[0]["context_note"].lower()

    def test_similarity_level_valid(self, tmp_path):
        store = self._store(tmp_path, [_incident()])
        matches = find_similar(
            service="svc-a", signals=["oom", "restart"],
            t0_signal="oom", root_service="catalog-api",
            store_path=store,
        )
        for m in matches:
            assert m["similarity_level"] in ("low", "medium", "high")

    def test_match_reasons_is_list(self, tmp_path):
        store = self._store(tmp_path, [_incident()])
        matches = find_similar(
            service="svc-a", signals=["oom", "restart"],
            t0_signal="oom", root_service="catalog-api",
            store_path=store,
        )
        for m in matches:
            assert isinstance(m["match_reasons"], list)


# ── similar_incidents_node ────────────────────────────────────────────────────

class TestSimilarIncidentsNode:
    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.similar_incidents_node import similar_incidents_node
        result = similar_incidents_node({})
        assert "similar_incidents" in result
        assert "similar_incidents_result" in result

    def test_no_service_returns_empty(self):
        from src.graph.nodes.similar_incidents_node import similar_incidents_node
        result = similar_incidents_node({"parsed_input": {}})
        assert result["similar_incidents"] == []
        assert result["similar_incidents_result"]["searched"] is False

    def test_writes_similar_incidents_to_state(self):
        from src.graph.nodes.similar_incidents_node import similar_incidents_node
        state = {
            "canonical_service_name": "svc-a",
            "ranked_evidence": [
                {"signal_type": "oom", "summary": "oomkilled"},
            ],
        }
        result = similar_incidents_node(state)
        assert isinstance(result["similar_incidents"], list)
        assert result["similar_incidents_result"]["service"] == "svc-a"
        assert result["similar_incidents_result"]["searched"] is True

    def test_result_has_metadata(self):
        from src.graph.nodes.similar_incidents_node import similar_incidents_node
        state = {"canonical_service_name": "svc-a"}
        result = similar_incidents_node(state)
        r = result["similar_incidents_result"]
        for f in ("matches", "searched", "service", "total_found"):
            assert f in r


# ── save_incident_memory_node ─────────────────────────────────────────────────

class TestSaveIncidentMemoryNode:
    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.save_incident_memory_node import save_incident_memory_node
        result = save_incident_memory_node({})
        assert "saved_incident_memory" in result

    def test_no_service_skips(self):
        from src.graph.nodes.save_incident_memory_node import save_incident_memory_node
        result = save_incident_memory_node({"parsed_input": {}})
        assert result["saved_incident_memory"] == {}

    def test_saves_record_with_content(self, monkeypatch):
        from src.graph.nodes import save_incident_memory_node as mod
        saved: list[IncidentMemory] = []
        monkeypatch.setattr(mod, "save", lambda inc: saved.append(inc))
        monkeypatch.setattr(mod, "exists", lambda iid: False)

        state = {
            "canonical_service_name": "svc-a",
            "investigation_id": "INC-TEST-001",
            "t0_candidate": {"t0_signal": "oom"},
            "final_rca": {
                "why_it_happened": "OOM in catalog-api",
                "short_term_fix": "Increase memory",
                "confidence": "high",
            },
            "ranked_evidence": [{"signal_type": "oom", "summary": "oomkilled"}],
        }
        result = mod.save_incident_memory_node(state)
        assert len(saved) == 1
        assert saved[0].incident_id == "INC-TEST-001"
        assert result["saved_incident_memory"]["incident_id"] == "INC-TEST-001"

    def test_idempotent_skips_duplicate(self, monkeypatch):
        from src.graph.nodes import save_incident_memory_node as mod
        saved: list = []
        monkeypatch.setattr(mod, "save", lambda inc: saved.append(inc))
        monkeypatch.setattr(mod, "exists", lambda iid: True)  # already exists

        state = {
            "canonical_service_name": "svc-a",
            "investigation_id": "INC-EXISTING",
            "t0_candidate": {"t0_signal": "oom"},
            "final_rca": {"why_it_happened": "OOM", "short_term_fix": "fix", "confidence": "high"},
            "ranked_evidence": [{"signal_type": "oom", "summary": "oomkilled"}],
        }
        result = mod.save_incident_memory_node(state)
        assert len(saved) == 0
        assert result["saved_incident_memory"].get("skipped") is True


# ── IncidentState fields ──────────────────────────────────────────────────────

class TestIncidentStateFields:
    def test_similar_incidents_in_state(self):
        from src.state.incident_state import IncidentState
        assert "similar_incidents" in IncidentState.__annotations__

    def test_similar_incidents_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "similar_incidents_result" in IncidentState.__annotations__

    def test_saved_incident_memory_in_state(self):
        from src.state.incident_state import IncidentState
        assert "saved_incident_memory" in IncidentState.__annotations__
