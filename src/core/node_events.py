"""
Node Event Helpers
===================
Thin helpers for graph nodes to emit investigation stream events.

Usage in a graph node:
    from src.core.node_events import node_started, node_completed, node_failed
    from src.core.event_stream import Stage

    def my_node(state):
        run_id = state.get("run_id") or ""
        node_started(run_id, Stage.K8S_AGENT, "Running K8s agent for catalog-api")
        try:
            result = ...
            node_completed(run_id, Stage.K8S_AGENT,
                           f"K8s: {len(result)} evidence items",
                           metadata={"evidence_count": len(result)})
        except Exception as e:
            node_failed(run_id, Stage.K8S_AGENT, str(e)[:100])
            raise
        return result
"""
from __future__ import annotations

from src.core.event_stream import emit


def node_started(run_id: str, stage: str, message: str, metadata: dict | None = None) -> None:
    """Emit a 'started' event for a graph node."""
    emit(run_id, stage, "started", message, metadata)


def node_completed(run_id: str, stage: str, message: str, metadata: dict | None = None) -> None:
    """Emit a 'completed' event for a graph node."""
    emit(run_id, stage, "completed", message, metadata)


def node_failed(run_id: str, stage: str, message: str, metadata: dict | None = None) -> None:
    """Emit a 'failed' event for a graph node."""
    emit(run_id, stage, "failed", message, metadata)


def node_skipped(run_id: str, stage: str, message: str, metadata: dict | None = None) -> None:
    """Emit a 'skipped' event for a graph node."""
    emit(run_id, stage, "skipped", message, metadata)
