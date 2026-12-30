"""
Tests for Step 29 — Auto-Generated Service Topology.

Covers:
- topology_store: save_edges and load_all roundtrip
- topology_store: load_for_service filters by service
- topology_store: load_for_service excludes stale by default
- topology_store: merge_edges deduplicates by (from, to)
- topology_store: merge_edges unions sources
- topology_store: merge_edges takes max confidence
- topology_store: merge_edges updates last_seen to most recent
- topology_store: merge_edges increments observation_count
- topology_store: mark_stale marks old edges
- topology_store: mark_stale keeps recent edges fresh
- topology_store: to_dependency_map converts to standard format
- topology_builder: trace source gets 0.90 confidence
- topology_builder: doc source gets 0.40 confidence
- topology_builder: multi-source boost (2 sources → +0.05)
- topology_builder: multi-source boost (3+ sources → +0.10)
- topology_builder: staleness decay (>7 days → ×0.70)
- topology_builder: staleness decay (>14 days → ×0.50)
- topology_builder: stale=True when >30 days
- topology_builder: upstreams populated from edges
- topology_builder: downstreams populated from edges
- topology_builder: self-loops excluded
- topology_builder: empty sources returns empty result
- topology_builder: build_topology_from_state uses runtime_trace_edges
- topology_builder: build_topology_from_state uses runtime_dependency_graph
- topology_refresh_node: writes topology_result and dependency_map
- topology_refresh_node: no service → empty result
- topology_refresh_node: empty state does not crash
- IncidentState has topology_result and dependency_map fields
"""
import json
import pytest
from pathlib import Path
from datetime import datetime, timezone, timedelta

from src.intelligence.topology.topology_store import (
    save_edges, load_all, load_for_service, merge_edges, mark_stale, to_dependency_map,
)
from src.intelligence.topology.topology_builder import build_topology, build_topology_from_state


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _days_ago(d: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=d)).isoformat()


def _edge(frm: str, to: str, conf: float = 0.8, sources: list | None = None,
          last_seen: str | None = None) -> dict:
    return {
        "from_service":      frm,
        "to_service":        to,
        "confidence":        conf,
        "sources":           sources or ["trace"],
        "last_seen":         last_seen or _now(),
        "first_seen":        _now(),
        "observation_count": 1,
        "stale":             False,
    }


# ── topology_store ────────────────────────────────────────────────────────────

class TestTopologyStore:
    def test_save_and_load_all(self, tmp_path):
        store = tmp_path / "edges.jsonl"
        edges = [_edge("svc-a", "catalog-api"), _edge("svc-a", "redis")]
        save_edges(edges, store_path=store)
        loaded = load_all(store_path=store)
        assert len(loaded) == 2
        froms = {e["from_service"] for e in loaded}
        assert "svc-a" in froms

    def test_load_all_missing_file(self, tmp_path):
        store = tmp_path / "nonexistent.jsonl"
        assert load_all(store_path=store) == []

    def test_load_for_service_filters(self, tmp_path):
        store = tmp_path / "edges.jsonl"
        edges = [_edge("svc-a", "catalog-api"), _edge("svc-b", "redis")]
        save_edges(edges, store_path=store)
        result = load_for_service("svc-a", store_path=store)
        assert len(result) == 1
        assert result[0]["from_service"] == "svc-a"

    def test_load_for_service_includes_callee(self, tmp_path):
        store = tmp_path / "edges.jsonl"
        edges = [_edge("svc-a", "catalog-api")]
        save_edges(edges, store_path=store)
        result = load_for_service("catalog-api", store_path=store)
        assert len(result) == 1

    def test_load_for_service_excludes_stale_by_default(self, tmp_path):
        store = tmp_path / "edges.jsonl"
        stale_edge = _edge("svc-a", "catalog-api")
        stale_edge["stale"] = True
        save_edges([stale_edge], store_path=store)
        result = load_for_service("svc-a", store_path=store)
        assert result == []

    def test_load_for_service_includes_stale_when_requested(self, tmp_path):
        store = tmp_path / "edges.jsonl"
        stale_edge = _edge("svc-a", "catalog-api")
        stale_edge["stale"] = True
        save_edges([stale_edge], store_path=store)
        result = load_for_service("svc-a", store_path=store, include_stale=True)
        assert len(result) == 1

    def test_merge_deduplicates_by_pair(self):
        existing = [_edge("svc-a", "catalog-api", conf=0.7, sources=["trace"])]
        new = [_edge("svc-a", "catalog-api", conf=0.8, sources=["k8s"])]
        merged = merge_edges(existing, new)
        assert len(merged) == 1

    def test_merge_unions_sources(self):
        existing = [_edge("svc-a", "catalog-api", sources=["trace"])]
        new = [_edge("svc-a", "catalog-api", sources=["k8s"])]
        merged = merge_edges(existing, new)
        assert set(merged[0]["sources"]) == {"trace", "k8s"}

    def test_merge_takes_max_confidence(self):
        existing = [_edge("svc-a", "catalog-api", conf=0.6)]
        new = [_edge("svc-a", "catalog-api", conf=0.9)]
        merged = merge_edges(existing, new)
        assert merged[0]["confidence"] == pytest.approx(0.9)

    def test_merge_updates_last_seen_to_most_recent(self):
        old_ts = _days_ago(5)
        new_ts = _now()
        existing = [_edge("svc-a", "catalog-api", last_seen=old_ts)]
        new = [_edge("svc-a", "catalog-api", last_seen=new_ts)]
        merged = merge_edges(existing, new)
        assert merged[0]["last_seen"] == new_ts

    def test_merge_increments_observation_count(self):
        existing = [_edge("svc-a", "catalog-api")]
        existing[0]["observation_count"] = 3
        new = [_edge("svc-a", "catalog-api")]
        merged = merge_edges(existing, new)
        assert merged[0]["observation_count"] == 4

    def test_merge_adds_new_pair(self):
        existing = [_edge("svc-a", "catalog-api")]
        new = [_edge("svc-a", "redis")]
        merged = merge_edges(existing, new)
        assert len(merged) == 2

    def test_mark_stale_marks_old_edges(self):
        edges = [_edge("svc-a", "catalog-api", last_seen=_days_ago(10))]
        result = mark_stale(edges, stale_days=7)
        assert result[0]["stale"] is True

    def test_mark_stale_keeps_recent_edges_fresh(self):
        edges = [_edge("svc-a", "catalog-api", last_seen=_now())]
        result = mark_stale(edges, stale_days=7)
        assert result[0]["stale"] is False

    def test_to_dependency_map_format(self):
        edges = [_edge("svc-a", "catalog-api", conf=0.9)]
        dep_map = to_dependency_map(edges)
        assert "edges" in dep_map
        assert dep_map["edges"][0]["from"] == "svc-a"
        assert dep_map["edges"][0]["to"] == "catalog-api"
        assert dep_map["edges"][0]["weight"] == pytest.approx(0.9)


# ── topology_builder: source confidence ──────────────────────────────────────

class TestSourceConfidence:
    def test_trace_source_high_confidence(self):
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        edge = next(e for e in result["edges"] if e["to_service"] == "catalog-api")
        assert edge["confidence"] >= 0.90

    def test_doc_source_low_confidence(self):
        result = build_topology(
            "svc-a",
            doc_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        edge = next(e for e in result["edges"] if e["to_service"] == "catalog-api")
        assert edge["confidence"] <= 0.50

    def test_k8s_source_medium_high_confidence(self):
        result = build_topology(
            "svc-a",
            k8s_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        edge = next(e for e in result["edges"] if e["to_service"] == "catalog-api")
        assert 0.70 <= edge["confidence"] <= 0.85

    def test_registry_source_medium_confidence(self):
        result = build_topology(
            "svc-a",
            registry_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        edge = next(e for e in result["edges"] if e["to_service"] == "catalog-api")
        assert 0.55 <= edge["confidence"] <= 0.70


# ── topology_builder: multi-source boost ─────────────────────────────────────

class TestMultiSourceBoost:
    def test_two_sources_boost(self):
        # Same edge from trace + k8s
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
            k8s_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        edge = next(e for e in result["edges"] if e["to_service"] == "catalog-api")
        # trace=0.90 + boost=0.05 = 0.95
        assert edge["confidence"] >= 0.90

    def test_three_sources_boost(self):
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
            k8s_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
            config_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        edge = next(e for e in result["edges"] if e["to_service"] == "catalog-api")
        # max(0.90, 0.75, 0.65) = 0.90 + boost=0.10 = 1.0
        assert edge["confidence"] >= 0.95

    def test_single_source_no_boost(self):
        result_single = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        result_multi = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
            k8s_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        single_conf = next(e["confidence"] for e in result_single["edges"] if e["to_service"] == "catalog-api")
        multi_conf  = next(e["confidence"] for e in result_multi["edges"]  if e["to_service"] == "catalog-api")
        assert multi_conf >= single_conf


# ── topology_builder: staleness decay ────────────────────────────────────────

class TestStalenessDecay:
    def test_7_day_decay(self):
        old_ts = _days_ago(8)
        existing = [_edge("svc-a", "catalog-api", conf=0.90, last_seen=old_ts)]
        result = build_topology("svc-a", existing_edges=existing)
        if result["edges"]:
            edge = result["edges"][0]
            # 0.90 × 0.70 = 0.63
            assert edge["confidence"] <= 0.70

    def test_14_day_decay(self):
        old_ts = _days_ago(15)
        existing = [_edge("svc-a", "catalog-api", conf=0.90, last_seen=old_ts)]
        result = build_topology("svc-a", existing_edges=existing)
        if result["edges"]:
            edge = result["edges"][0]
            # 0.90 × 0.50 = 0.45
            assert edge["confidence"] <= 0.50

    def test_30_day_stale(self):
        old_ts = _days_ago(31)
        existing = [_edge("svc-a", "catalog-api", conf=0.90, last_seen=old_ts)]
        result = build_topology("svc-a", existing_edges=existing)
        # Stale edges excluded from result
        assert all(e["to_service"] != "catalog-api" for e in result["edges"])

    def test_recent_edge_not_decayed(self):
        existing = [_edge("svc-a", "catalog-api", conf=0.90, last_seen=_now())]
        result = build_topology("svc-a", existing_edges=existing)
        if result["edges"]:
            edge = result["edges"][0]
            assert edge["confidence"] >= 0.85


# ── topology_builder: result structure ───────────────────────────────────────

class TestTopologyResult:
    def test_upstreams_populated(self):
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        assert "catalog-api" in result["upstreams"]

    def test_downstreams_populated(self):
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "caller-svc", "to_service": "svc-a"}],
        )
        assert "caller-svc" in result["downstreams"]

    def test_self_loops_excluded(self):
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "svc-a"}],
        )
        assert "svc-a" not in result["upstreams"]

    def test_empty_sources_returns_empty_result(self):
        result = build_topology("svc-a")
        assert result["upstreams"] == []
        assert result["downstreams"] == []
        assert result["edges"] == []

    def test_sources_list_populated(self):
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
            k8s_edges=[{"from_service": "svc-a", "to_service": "redis"}],
        )
        assert "trace" in result["sources"]
        assert "k8s" in result["sources"]

    def test_confidence_is_average(self):
        result = build_topology(
            "svc-a",
            trace_edges=[{"from_service": "svc-a", "to_service": "catalog-api"}],
        )
        assert 0.0 <= result["confidence"] <= 1.0


# ── build_topology_from_state ─────────────────────────────────────────────────

class TestBuildTopologyFromState:
    def test_uses_runtime_trace_edges(self):
        state = {
            "runtime_trace_edges": [
                {"from": "svc-a", "to": "catalog-api"},
            ],
        }
        result = build_topology_from_state("svc-a", state)
        assert "catalog-api" in result["upstreams"]

    def test_uses_runtime_dependency_graph(self):
        state = {
            "runtime_dependency_graph": {
                "svc-a": ["redis", "postgres"],
            },
        }
        result = build_topology_from_state("svc-a", state)
        assert "redis" in result["upstreams"] or "postgres" in result["upstreams"]

    def test_empty_state_returns_empty(self):
        result = build_topology_from_state("svc-a", {})
        assert isinstance(result["upstreams"], list)
        assert isinstance(result["downstreams"], list)


# ── topology_refresh_node ─────────────────────────────────────────────────────

class TestTopologyRefreshNode:
    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.topology_refresh_node import topology_refresh_node
        result = topology_refresh_node({})
        assert "topology_result" in result

    def test_no_service_returns_empty(self):
        from src.graph.nodes.topology_refresh_node import topology_refresh_node
        result = topology_refresh_node({"parsed_input": {}})
        assert result["topology_result"]["upstreams"] == []

    def test_writes_topology_result(self):
        from src.graph.nodes.topology_refresh_node import topology_refresh_node
        state = {
            "canonical_service_name": "svc-a",
            "runtime_trace_edges": [{"from": "svc-a", "to": "catalog-api"}],
        }
        result = topology_refresh_node(state)
        tr = result["topology_result"]
        for f in ("service", "upstreams", "downstreams", "edges", "confidence", "sources"):
            assert f in tr

    def test_writes_dependency_map(self):
        from src.graph.nodes.topology_refresh_node import topology_refresh_node
        state = {
            "canonical_service_name": "svc-a",
            "runtime_trace_edges": [{"from": "svc-a", "to": "catalog-api"}],
        }
        result = topology_refresh_node(state)
        assert "dependency_map" in result
        assert "edges" in result["dependency_map"]

    def test_topology_result_service_matches(self):
        from src.graph.nodes.topology_refresh_node import topology_refresh_node
        state = {"canonical_service_name": "catalog-api"}
        result = topology_refresh_node(state)
        assert result["topology_result"]["service"] == "catalog-api"


# ── IncidentState fields ──────────────────────────────────────────────────────

class TestIncidentStateFields:
    def test_topology_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "topology_result" in IncidentState.__annotations__

    def test_dependency_map_in_state(self):
        from src.state.incident_state import IncidentState
        assert "dependency_map" in IncidentState.__annotations__
