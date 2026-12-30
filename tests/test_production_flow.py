"""
Tests for Production Step 17 — clean production flow.

Covers:
- PENDING_CONFIRMATION is no longer a plain dict (is _PendingProxy)
- _PendingProxy supports all dict-like operations
- _PendingProxy routes to per-thread session_state (not process-global)
- Two different thread_ids have isolated pending state
- Legacy package exists and re-exports the correct nodes
- Legacy nodes are still importable from original locations (backward compat)
- docs/FINAL_FLOW.md exists and has all required sections
- No 'global PENDING_CONFIRMATION' in chat_graph.py
- No 'global _LAST_OUTER_ROUTE_CONTEXT' in chat_graph.py
"""
import pytest
from pathlib import Path


# ── _PendingProxy is not a plain dict ────────────────────────────────────────

class TestPendingProxy:
    def _set_thread(self, thread_id: str) -> None:
        """Set the current thread_id in the module fallback so proxy can find it."""
        from src.graph.builders.chat_graph import _MODULE_FALLBACK
        _MODULE_FALLBACK["_current_thread_id"] = thread_id

    def test_pending_confirmation_is_proxy(self):
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION, _PendingProxy
        assert isinstance(PENDING_CONFIRMATION, _PendingProxy)

    def test_proxy_supports_get(self):
        from src.graph.builders.chat_graph import _set_pending, _clear_pending
        tid = "proxy-test-get"
        self._set_thread(tid)
        _clear_pending(tid)
        _set_pending(tid, {"key": "val"})
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION as proxy
        assert proxy.get("key") == "val"
        assert proxy.get("missing", "default") == "default"

    def test_proxy_supports_bool(self):
        from src.graph.builders.chat_graph import _set_pending, _clear_pending
        tid = "proxy-test-bool"
        self._set_thread(tid)
        _clear_pending(tid)
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION as proxy
        assert not proxy  # empty = falsy
        _set_pending(tid, {"type": "entity"})
        assert proxy  # non-empty = truthy

    def test_proxy_supports_clear(self):
        from src.graph.builders.chat_graph import _set_pending, _get_pending
        tid = "proxy-test-clear"
        self._set_thread(tid)
        _set_pending(tid, {"type": "entity"})
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION as proxy
        proxy.clear()
        assert _get_pending(tid) == {}

    def test_proxy_supports_setitem(self):
        from src.graph.builders.chat_graph import _get_pending, _clear_pending
        tid = "proxy-test-setitem"
        self._set_thread(tid)
        _clear_pending(tid)
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION as proxy
        proxy["type"] = "environment"
        pending = _get_pending(tid)
        assert pending.get("type") == "environment"

    def test_proxy_supports_contains(self):
        from src.graph.builders.chat_graph import _set_pending
        tid = "proxy-test-contains"
        self._set_thread(tid)
        _set_pending(tid, {"type": "entity"})
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION as proxy
        assert "type" in proxy
        assert "missing" not in proxy

    def test_proxy_supports_pop(self):
        from src.graph.builders.chat_graph import _set_pending, _get_pending
        tid = "proxy-test-pop"
        self._set_thread(tid)
        _set_pending(tid, {"type": "entity", "key": "val"})
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION as proxy
        val = proxy.pop("key", None)
        assert val == "val"
        assert "key" not in _get_pending(tid)

    def test_proxy_supports_update(self):
        from src.graph.builders.chat_graph import _set_pending, _get_pending
        tid = "proxy-test-update"
        self._set_thread(tid)
        _set_pending(tid, {"type": "entity"})
        from src.graph.builders.chat_graph import PENDING_CONFIRMATION as proxy
        proxy.update({"extra": "data"})
        pending = _get_pending(tid)
        assert pending.get("extra") == "data"
        assert pending.get("type") == "entity"


def _get_pending(thread_id):
    from src.graph.builders.chat_graph import _get_pending as gp
    return gp(thread_id)


# ── Per-thread isolation ──────────────────────────────────────────────────────

class TestPerThreadIsolation:
    def test_different_threads_have_isolated_state(self):
        from src.graph.builders.chat_graph import _set_pending, _get_pending, _clear_pending
        _clear_pending("thread-a")
        _clear_pending("thread-b")

        _set_pending("thread-a", {"type": "entity", "service": "svc-a"})
        _set_pending("thread-b", {"type": "environment", "namespace": "ns-b"})

        a = _get_pending("thread-a")
        b = _get_pending("thread-b")

        assert a.get("service") == "svc-a"
        assert b.get("namespace") == "ns-b"
        assert a.get("namespace") is None
        assert b.get("service") is None

    def test_clear_one_thread_does_not_affect_other(self):
        from src.graph.builders.chat_graph import _set_pending, _get_pending, _clear_pending
        _set_pending("thread-x", {"type": "entity"})
        _set_pending("thread-y", {"type": "escalation"})

        _clear_pending("thread-x")

        assert _get_pending("thread-x") == {}
        assert _get_pending("thread-y").get("type") == "escalation"

    def test_set_route_ctx_is_per_thread(self):
        from src.graph.builders.chat_graph import _set_route_ctx, _get_route_ctx
        _set_route_ctx("thread-1", {"requires_live_service": True, "intent": "investigate"})
        _set_route_ctx("thread-2", {"requires_live_service": False, "intent": "direct_k8s"})

        ctx1 = _get_route_ctx("thread-1")
        ctx2 = _get_route_ctx("thread-2")

        assert ctx1.get("requires_live_service") is True
        assert ctx2.get("requires_live_service") is False


# ── No process-global state ───────────────────────────────────────────────────

class TestNoProcessGlobals:
    def test_no_global_pending_confirmation_assignment(self):
        """chat_graph.py must not use 'global PENDING_CONFIRMATION'."""
        content = Path("src/graph/builders/chat_graph.py").read_text(encoding="utf-8")
        assert "global PENDING_CONFIRMATION" not in content

    def test_no_global_last_outer_route_context(self):
        """chat_graph.py must not use 'global _LAST_OUTER_ROUTE_CONTEXT'."""
        content = Path("src/graph/builders/chat_graph.py").read_text(encoding="utf-8")
        assert "global _LAST_OUTER_ROUTE_CONTEXT" not in content

    def test_pending_proxy_class_exists(self):
        from src.graph.builders.chat_graph import _PendingProxy
        assert _PendingProxy is not None

    def test_per_thread_helpers_exist(self):
        from src.graph.builders.chat_graph import (
            _get_pending, _set_pending, _clear_pending,
            _get_route_ctx, _set_route_ctx,
        )
        for fn in (_get_pending, _set_pending, _clear_pending,
                   _get_route_ctx, _set_route_ctx):
            assert callable(fn)


# ── Legacy package ────────────────────────────────────────────────────────────

class TestLegacyPackage:
    def test_legacy_init_exists(self):
        assert Path("src/legacy/__init__.py").exists()

    def test_legacy_logs_chat_exists(self):
        assert Path("src/legacy/logs_chat.py").exists()

    def test_legacy_rca_summary_exists(self):
        assert Path("src/legacy/rca_summary.py").exists()

    def test_legacy_recommendation_chat_exists(self):
        assert Path("src/legacy/recommendation_chat.py").exists()

    def test_legacy_logs_chat_importable(self):
        from src.legacy.logs_chat import logs_chat_node
        assert callable(logs_chat_node)

    def test_legacy_rca_summary_importable(self):
        from src.legacy.rca_summary import rca_summary_node
        assert callable(rca_summary_node)

    def test_legacy_recommendation_chat_importable(self):
        from src.legacy.recommendation_chat import recommendation_chat_node
        assert callable(recommendation_chat_node)

    def test_original_locations_still_work(self):
        """Backward compat: original import paths must still work."""
        from src.graph.nodes.logs_chat import logs_chat_node
        from src.graph.nodes.rca_summary import rca_summary_node
        from src.graph.nodes.recommendation_chat import recommendation_chat_node
        assert callable(logs_chat_node)
        assert callable(rca_summary_node)
        assert callable(recommendation_chat_node)


# ── Architecture doc ──────────────────────────────────────────────────────────

class TestArchitectureDoc:
    def test_final_flow_md_exists(self):
        assert Path("docs/FINAL_FLOW.md").exists()

    def test_has_direct_mode_section(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "Direct Mode" in content or "direct_agent_graph" in content

    def test_has_full_incident_section(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "Full Incident" in content or "incident_graph" in content

    def test_has_agent_output_contract(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "AgentFinding" in content or "agent output" in content.lower()

    def test_has_evidence_flow(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "Evidence" in content and "ranker" in content.lower()

    def test_has_rca_flow(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "RCA" in content and "generator" in content.lower()

    def test_has_safety_rules(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "Safety" in content or "read-only" in content.lower()

    def test_has_state_fields_table(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "time_window" in content and "ranked_evidence" in content

    def test_has_multi_user_safety_section(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "Multi-User" in content or "per-thread" in content.lower()

    def test_has_intelligence_layer_table(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "intelligence/t0/detector" in content
        assert "intelligence/dependency/pivot" in content

    def test_has_legacy_nodes_section(self):
        content = Path("docs/FINAL_FLOW.md").read_text(encoding="utf-8")
        assert "Legacy" in content
        assert "logs_chat" in content
