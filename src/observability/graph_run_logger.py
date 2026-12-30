"""
Graph Run Logger
=================
Backward-compat wrapper around src/core/observability.py.

Writes to artifacts/observability/graph_runs.jsonl (legacy path, kept for
existing tooling) AND delegates to observability.log_run() which writes the
full structured record to artifacts/observability/runs.jsonl.

Never raises — observability must not break the graph.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOG_PATH = Path("artifacts/observability/graph_runs.jsonl")


def log_graph_run(
    state: dict,
    duration_s: float,
    error: str = "",
) -> None:
    """
    Call this after every graph.invoke() completes (or fails).
    Writes a compact record to graph_runs.jsonl (legacy) and
    delegates to observability.log_run() for the full structured record.
    Never raises.
    """
    # ── Full structured record via observability module ───────────────────────
    try:
        from src.core.observability import log_run
        log_run(state=state, duration_s=duration_s, error=error)
    except Exception:
        pass

    # ── Legacy compact record ─────────────────────────────────────────────────
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

        parsed   = state.get("parsed_input") or {}
        rca      = state.get("rca_report") or {}
        budget   = state.get("investigation_budget") or {}
        coverage = state.get("evidence_coverage") or {}
        tw       = state.get("time_window") or {}

        record: dict[str, Any] = {
            "ts":          datetime.now(timezone.utc).isoformat(),
            "thread_id":   state.get("investigation_id") or state.get("active_incident_id") or "",
            "user_id":     state.get("user_id") or "",
            "user_intent": state.get("router_classified_intent") or "",
            "selected_mode": state.get("routing_mode") or "",
            "target_domain": state.get("router_classified_domain") or state.get("target_domain") or "",
            "service": (
                state.get("canonical_service_name")
                or parsed.get("service_name")
                or state.get("active_service") or ""
            ),
            "namespace":   state.get("resolved_namespace") or parsed.get("namespace") or "",
            "time_window": {
                "start_time": tw.get("start_time") or parsed.get("incident_time") or "",
                "end_time":   tw.get("end_time") or "",
                "source":     tw.get("source") or "",
            },
            "agents_called":        state.get("completed_nodes") or [],
            "investigation_rounds": state.get("investigation_rounds") or 0,
            "budget_exhausted":     budget.get("exhausted", False),
            "evidence_count":       len(state.get("normalized_evidence") or []),
            "ranked_evidence_count": len(state.get("ranked_evidence") or []),
            "evidence_coverage_score": coverage.get("coverage_score") or 0.0,
            "confidence":           state.get("confidence") or rca.get("confidence") or "",
            "weighted_confidence_score": state.get("weighted_confidence_score") or 0.0,
            "final_root_cause": (
                rca.get("probable_root_cause")
                or state.get("probable_root_cause") or ""
            ),
            "dependency_pivot_service": state.get("dependency_pivot_service") or "",
            "dependency_chain_length":  len(state.get("dependency_causal_chain") or []),
            "latency_s":   round(duration_s, 3),
            "error":       error[:300] if error else "",
            "has_errors":  bool(state.get("has_errors") or error),
        }

        with _LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
        from src.core.log_shipper import rotate_and_ship
        rotate_and_ship(_LOG_PATH)

    except Exception:
        pass
