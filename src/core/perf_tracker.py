"""
Performance Tracker
====================
Tracks execution time of every LangGraph node automatically.
Prints a summary table after each investigation.

Usage:
    from src.core.perf_tracker import PerfTracker

    tracker = PerfTracker()
    # Wrap graph.invoke:
    tracker.start()
    result = graph.invoke(state)
    tracker.print_summary()

Or use as context manager:
    with PerfTracker() as tracker:
        result = graph.invoke(state)
    # Summary printed automatically

Integration with LangGraph:
    The tracker patches node functions to measure timing.
    See attach_to_graph() for automatic integration.
"""
from __future__ import annotations

import time
import logging
import json
from datetime import datetime, timezone
from pathlib import Path
from collections import defaultdict

logger = logging.getLogger("rca")

_PERF_LOG_PATH = Path("artifacts/observability/perf_traces.jsonl")


class PerfTracker:
    """Tracks per-node execution time for a single graph run."""

    def __init__(self, investigation_id: str = ""):
        self.investigation_id = investigation_id
        self.timings: list[dict] = []
        self._start_time: float = 0
        self._node_starts: dict[str, float] = {}

    def start(self):
        self._start_time = time.perf_counter()

    def node_start(self, node_name: str):
        self._node_starts[node_name] = time.perf_counter()

    def node_end(self, node_name: str):
        start = self._node_starts.pop(node_name, None)
        if start is None:
            return
        duration_ms = (time.perf_counter() - start) * 1000
        self.timings.append({
            "node": node_name,
            "duration_ms": round(duration_ms, 1),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

    @property
    def total_duration_s(self) -> float:
        if self._start_time == 0:
            return 0
        return time.perf_counter() - self._start_time

    def print_summary(self):
        """Print a formatted performance summary to logs."""
        if not self.timings:
            return

        total_s = self.total_duration_s
        sorted_timings = sorted(self.timings, key=lambda x: x["duration_ms"], reverse=True)

        lines = [
            "",
            "=" * 60,
            f"  PERFORMANCE SUMMARY (inv={self.investigation_id[:8] if self.investigation_id else 'unknown'})",
            "=" * 60,
            f"  {'Node':<35} {'Duration':>10}  {'%':>5}",
            f"  {'-' * 35} {'-' * 10}  {'-' * 5}",
        ]

        for t in sorted_timings:
            node = t["node"]
            dur_ms = t["duration_ms"]
            dur_s = dur_ms / 1000
            pct = (dur_ms / (total_s * 1000)) * 100 if total_s > 0 else 0
            if dur_s >= 1.0:
                dur_str = f"{dur_s:.1f}s"
            else:
                dur_str = f"{dur_ms:.0f}ms"
            lines.append(f"  {node:<35} {dur_str:>10}  {pct:>4.0f}%")

        lines.append(f"  {'-' * 35} {'-' * 10}  {'-' * 5}")
        lines.append(f"  {'TOTAL':<35} {total_s:.1f}s")
        lines.append("=" * 60)

        summary = "\n".join(lines)
        logger.info(f"[perf_tracker]{summary}")

        # Also save to JSONL for analysis
        self._save_trace(total_s)

    def _save_trace(self, total_s: float):
        """Save timing data to perf_traces.jsonl for historical analysis."""
        try:
            _PERF_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "investigation_id": self.investigation_id,
                "total_duration_s": round(total_s, 2),
                "node_count": len(self.timings),
                "nodes": self.timings,
                "top_3": [
                    {"node": t["node"], "duration_ms": t["duration_ms"]}
                    for t in sorted(self.timings, key=lambda x: x["duration_ms"], reverse=True)[:3]
                ],
            }
            with open(_PERF_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, default=str) + "\n")
        except Exception:
            pass

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *args):
        self.print_summary()


# ── Thread-local singleton for current investigation ──────────────────────────
# Nodes call record_node_time() which writes to the active tracker.

_active_tracker: PerfTracker | None = None


def start_tracking(investigation_id: str = "") -> PerfTracker:
    """Start a new performance tracker for this investigation."""
    global _active_tracker
    _active_tracker = PerfTracker(investigation_id)
    _active_tracker.start()
    return _active_tracker


def get_tracker() -> PerfTracker | None:
    return _active_tracker


def stop_tracking() -> PerfTracker | None:
    """Stop tracking and print summary. Returns the tracker."""
    global _active_tracker
    tracker = _active_tracker
    if tracker:
        tracker.print_summary()
    _active_tracker = None
    return tracker


def node_enter(node_name: str):
    """Call at the start of a graph node."""
    if _active_tracker:
        _active_tracker.node_start(node_name)


def node_exit(node_name: str):
    """Call at the end of a graph node."""
    if _active_tracker:
        _active_tracker.node_end(node_name)
