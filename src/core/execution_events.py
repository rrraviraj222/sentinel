"""
Execution Events - Backend event emitter for live investigation trace.
======================================================================
Thread-safe event collection during graph execution.
Nodes emit events; UI reads them after invocation completes.
"""

import time
import threading
from dataclasses import dataclass, field, asdict

_lock = threading.Lock()
_events: list = []
_start_time: float = 0.0


@dataclass
class ExecutionEvent:
    timestamp: float
    node: str
    status: str  # pending | running | completed | failed | skipped
    reason: str = ""
    tool: str = ""
    summary: str = ""
    duration_ms: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def reset_events():
    """Clear events for a new investigation run."""
    global _events, _start_time
    with _lock:
        _events = []
        _start_time = time.perf_counter()


def emit_event(
    node: str,
    status: str,
    reason: str = "",
    tool: str = "",
    summary: str = "",
    duration_ms: float = 0.0,
):
    """Emit an execution event from any node/tool."""
    event = ExecutionEvent(
        timestamp=time.perf_counter() - _start_time,
        node=node,
        status=status,
        reason=reason,
        tool=tool,
        summary=summary[:200] if summary else "",
        duration_ms=round(duration_ms, 1),
    )
    with _lock:
        _events.append(event)


def get_events() -> list[dict]:
    """Get all collected events as dicts."""
    with _lock:
        return [e.to_dict() for e in _events]


def get_events_summary() -> dict:
    """Get summary stats of the current run."""
    with _lock:
        completed = sum(1 for e in _events if e.status == "completed")
        failed = sum(1 for e in _events if e.status == "failed")
        skipped = sum(1 for e in _events if e.status == "skipped")
        running = sum(1 for e in _events if e.status == "running")
        total_ms = sum(e.duration_ms for e in _events if e.status == "completed")
        return {
            "total_events": len(_events),
            "completed": completed,
            "failed": failed,
            "skipped": skipped,
            "running": running,
            "total_duration_ms": round(total_ms, 1),
        }
