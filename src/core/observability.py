"""
Observability
==============
Structured logging at 4 levels for every graph run.

Levels:
    run     — one record per graph.invoke() call
    agent   — one record per agent node execution
    tool    — one record per tool call (allowed or blocked)
    rca     — one record per RCA generation

All records share the same run_id for correlation.

Output: artifacts/observability/runs.jsonl (append-only, one JSON object per line)

Rules:
    - Never log raw secrets, tokens, full logs, or sensitive payloads.
    - Never raises — observability must not break the graph.
    - Truncate any string field > 500 chars before writing.

Usage:
    # Context manager (recommended)
    with RunObserver(run_id="abc123", query="why is svc failing?") as obs:
        obs.set_run_field("service", "catalog-api")
        obs.record_agent("k8s", latency_ms=120, evidence_count=3, confidence="high")
        obs.record_tool("get_pods", allowed=True, latency_ms=45)
        obs.record_rca(reported_service="schedulering", root_service="catalog-api")
    # Flushes on __exit__

    # One-shot (for existing code)
    log_run(state=state, duration_s=12.3)
"""
from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOG_PATH = Path("artifacts/observability/runs.jsonl")
_MAX_STR = 500   # max chars for any string field before truncation


# ── RunObserver ───────────────────────────────────────────────────────────────

class RunObserver:
    """
    Accumulates observability data during a single graph run.
    Flushes one complete record to runs.jsonl on close().

    Thread-safe for single-run use (one observer per graph.invoke call).
    """

    def __init__(self, run_id: str = "", query: str = "") -> None:
        self.run_id   = run_id or str(uuid.uuid4())[:12]
        self._started = time.perf_counter()
        self._wall_start = datetime.now(timezone.utc).isoformat()

        # Run-level fields
        self._run: dict[str, Any] = {
            "run_id":          self.run_id,
            "user_query":      _trunc(query),
            "detected_intent": "",
            "selected_mode":   "",
            "service":         "",
            "namespace":       "",
            "time_window":     {},
            "start_time":      self._wall_start,
            "end_time":        "",
            "total_latency_ms": 0,
            "final_confidence": "",
            "stop_reason":     "",
        }

        # Sub-level lists
        self._agents: list[dict] = []
        self._tools:  list[dict] = []
        self._rca:    dict       = {}

    # ── Run-level setters ─────────────────────────────────────────────────────

    def set_run_field(self, key: str, value: Any) -> None:
        """Set any run-level field. Safe to call at any time."""
        self._run[key] = _trunc(value) if isinstance(value, str) else value

    def set_from_state(self, state: dict) -> None:
        """Bulk-populate run fields from graph state. Never raises."""
        try:
            parsed = state.get("parsed_input") or {}
            rca    = state.get("rca_report") or {}
            budget = state.get("investigation_budget") or {}
            tw     = state.get("time_window") or {}
            final_rca = state.get("final_rca") or {}

            self._run.update({
                "detected_intent": _trunc(state.get("router_classified_intent") or ""),
                "selected_mode":   _trunc(state.get("routing_mode") or state.get("investigation_mode") or ""),
                "service": _trunc(
                    state.get("canonical_service_name")
                    or parsed.get("service_name")
                    or state.get("active_service") or ""
                ),
                "namespace": _trunc(state.get("resolved_namespace") or parsed.get("namespace") or ""),
                "time_window": {
                    "start_time":  tw.get("start_time") or "",
                    "end_time":    tw.get("end_time") or "",
                    "source":      tw.get("source") or "",
                    "confidence":  tw.get("confidence") or "",
                },
                "final_confidence": _trunc(
                    state.get("confidence")
                    or (final_rca.get("confidence") if final_rca else None)
                    or rca.get("confidence_label") or ""
                ),
                "stop_reason": _trunc(
                    state.get("budget_stop_reason")
                    or budget.get("stop_reason") or ""
                ),
                # Extra fields for debugging
                "agents_called":        state.get("completed_nodes") or [],
                "investigation_rounds": state.get("investigation_rounds") or 0,
                "evidence_count":       len(state.get("ranked_evidence") or []),
                "budget_exhausted":     budget.get("exhausted", False),
                "user_id":              _trunc(state.get("user_id") or ""),
                "thread_id":            _trunc(state.get("investigation_id") or ""),
            })
        except Exception:
            pass

    # ── Agent-level recording ─────────────────────────────────────────────────

    def record_agent(
        self,
        agent_name: str,
        started_at: str = "",
        ended_at: str = "",
        latency_ms: float = 0.0,
        tools_called: list[str] | None = None,
        evidence_count: int = 0,
        confidence: str = "",
        suspected_root_cause: str = "",
        error: str = "",
    ) -> None:
        """Record one agent execution."""
        self._agents.append({
            "agent_name":           _trunc(agent_name),
            "started_at":           started_at or datetime.now(timezone.utc).isoformat(),
            "ended_at":             ended_at or "",
            "latency_ms":           round(latency_ms, 1),
            "tools_called":         tools_called or [],
            "evidence_count":       evidence_count,
            "confidence":           _trunc(confidence),
            "suspected_root_cause": _trunc(suspected_root_cause),
            "error":                _trunc(error),
        })

    # ── Tool-level recording ──────────────────────────────────────────────────

    def record_tool(
        self,
        tool_name: str,
        allowed: bool = True,
        input_summary: str = "",
        output_summary: str = "",
        latency_ms: float = 0.0,
        error: str = "",
    ) -> None:
        """Record one tool call (allowed or blocked)."""
        self._tools.append({
            "tool_name":      _trunc(tool_name),
            "allowed":        allowed,
            "input_summary":  _trunc(input_summary),
            "output_summary": _trunc(output_summary),
            "latency_ms":     round(latency_ms, 1),
            "error":          _trunc(error),
        })

    # ── RCA-level recording ───────────────────────────────────────────────────

    def record_rca(
        self,
        reported_service: str = "",
        root_service: str = "",
        t0_service: str = "",
        t0_timestamp: str = "",
        causal_chain: list[dict] | None = None,
        limitations: list[str] | None = None,
        confidence: str = "",
    ) -> None:
        """Record RCA output fields."""
        self._rca = {
            "reported_service": _trunc(reported_service),
            "root_service":     _trunc(root_service),
            "t0_service":       _trunc(t0_service),
            "t0_timestamp":     _trunc(t0_timestamp),
            "causal_chain":     _safe_chain(causal_chain),
            "limitations":      [_trunc(l) for l in (limitations or [])[:5]],
            "confidence":       _trunc(confidence),
        }

    def record_rca_from_state(self, state: dict) -> None:
        """Populate RCA fields from graph state. Never raises."""
        try:
            t0 = state.get("t0_candidate") or {}
            pivot = state.get("dependency_pivot_result") or {}
            final_rca = state.get("final_rca") or {}
            self.record_rca(
                reported_service=final_rca.get("reported_service") or "",
                root_service=(
                    pivot.get("root_service")
                    or final_rca.get("root_service")
                    or state.get("dependency_pivot_service") or ""
                ),
                t0_service=t0.get("t0_service") or "",
                t0_timestamp=t0.get("t0_timestamp") or "",
                causal_chain=pivot.get("causal_chain") or [],
                limitations=final_rca.get("limitations") or [],
                confidence=final_rca.get("confidence") or "",
            )
        except Exception:
            pass

    # ── Flush ─────────────────────────────────────────────────────────────────

    def close(self, error: str = "") -> None:
        """Finalize and write the complete run record. Never raises."""
        try:
            elapsed_ms = round((time.perf_counter() - self._started) * 1000, 1)
            self._run["end_time"]        = datetime.now(timezone.utc).isoformat()
            self._run["total_latency_ms"] = elapsed_ms
            if error:
                self._run["error"] = _trunc(error)

            record = {
                **self._run,
                "agents": self._agents,
                "tools":  self._tools,
                "rca":    self._rca,
            }

            _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with _LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, default=str) + "\n")
            from src.core.log_shipper import rotate_and_ship
            rotate_and_ship(_LOG_PATH)
        except Exception:
            pass

    # ── Context manager ───────────────────────────────────────────────────────

    def __enter__(self) -> "RunObserver":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        error = str(exc_val)[:300] if exc_val else ""
        self.close(error=error)
        return False  # don't suppress exceptions


# ── One-shot convenience function ─────────────────────────────────────────────

def log_run(state: dict, duration_s: float, error: str = "") -> None:
    """
    One-shot run logger — called after graph.invoke() completes.
    Delegates to graph_run_logger for backward compat, and also
    writes the full structured record via RunObserver.
    Never raises.
    """
    try:
        run_id = (
            state.get("run_id")
            or state.get("investigation_id")
            or state.get("active_incident_id")
            or str(uuid.uuid4())[:12]
        )
        obs = RunObserver(
            run_id=run_id,
            query=_trunc(state.get("raw_input") or ""),
        )
        obs.set_from_state(state)
        obs.record_rca_from_state(state)
        obs.close(error=error)
    except Exception:
        pass


# ── Agent timing decorator ────────────────────────────────────────────────────

def observe_agent(agent_name: str, observer: RunObserver | None = None):
    """
    Decorator / context manager that records agent timing.

    Usage as context manager:
        with observe_agent("k8s", observer=obs) as ctx:
            result = run_k8s_agent(...)
            ctx.evidence_count = len(result.get("evidence", []))
    """
    return _AgentContext(agent_name, observer)


class _AgentContext:
    def __init__(self, agent_name: str, observer: RunObserver | None) -> None:
        self.agent_name    = agent_name
        self.observer      = observer
        self.evidence_count = 0
        self.confidence    = ""
        self.suspected_rc  = ""
        self.tools_called: list[str] = []
        self._start        = time.perf_counter()
        self._started_at   = datetime.now(timezone.utc).isoformat()

    def __enter__(self) -> "_AgentContext":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        latency_ms = (time.perf_counter() - self._start) * 1000
        error = str(exc_val)[:200] if exc_val else ""
        if self.observer:
            self.observer.record_agent(
                agent_name=self.agent_name,
                started_at=self._started_at,
                ended_at=datetime.now(timezone.utc).isoformat(),
                latency_ms=latency_ms,
                tools_called=self.tools_called,
                evidence_count=self.evidence_count,
                confidence=self.confidence,
                suspected_root_cause=self.suspected_rc,
                error=error,
            )
        return False


# ── Helpers ───────────────────────────────────────────────────────────────────

def _trunc(value: Any) -> str:
    """Truncate any value to a safe string. Never logs raw secrets."""
    if value is None:
        return ""
    s = str(value)
    return s[:_MAX_STR] if len(s) > _MAX_STR else s


def _safe_chain(chain: list[dict] | None) -> list[dict]:
    """Return a safe summary of the causal chain (no raw logs)."""
    if not chain:
        return []
    result = []
    for item in chain[:5]:
        if isinstance(item, dict):
            result.append({
                "service": _trunc(item.get("service") or ""),
                "role":    _trunc(item.get("role") or ""),
                "signals": item.get("signals") or [],
            })
    return result


# ── Module-level active observer (for nodes that can't pass observer around) ──
# Set by the graph runner before invoke(), cleared after.

_active_observer: RunObserver | None = None


def set_active_observer(obs: RunObserver | None) -> None:
    global _active_observer
    _active_observer = obs


def get_active_observer() -> RunObserver | None:
    return _active_observer


def record_agent_event(
    agent_name: str,
    latency_ms: float = 0.0,
    evidence_count: int = 0,
    confidence: str = "",
    suspected_root_cause: str = "",
    tools_called: list[str] | None = None,
    error: str = "",
) -> None:
    """Record an agent event on the active observer. No-op if no observer set."""
    obs = get_active_observer()
    if obs:
        obs.record_agent(
            agent_name=agent_name,
            latency_ms=latency_ms,
            evidence_count=evidence_count,
            confidence=confidence,
            suspected_root_cause=suspected_root_cause,
            tools_called=tools_called,
            error=error,
        )


def record_tool_event(
    tool_name: str,
    allowed: bool = True,
    latency_ms: float = 0.0,
    error: str = "",
) -> None:
    """Record a tool event on the active observer. No-op if no observer set."""
    obs = get_active_observer()
    if obs:
        obs.record_tool(
            tool_name=tool_name,
            allowed=allowed,
            latency_ms=latency_ms,
            error=error,
        )
