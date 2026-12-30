"""
Node Execution Timing
======================
Tracks execution time for every graph node.
Collects metrics for performance monitoring.
"""

import time
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, field

from src.common.logger import get_logger

logger = get_logger()

# Global metrics store
_metrics: dict = defaultdict(list)
_current_timer: ContextVar[float] = ContextVar("current_timer", default=0.0)


@dataclass
class NodeMetrics:
    """Metrics for a single node execution."""
    node_name: str
    duration_ms: float
    success: bool
    error: str = ""
    timestamp: float = field(default_factory=time.time)


def start_timer() -> float:
    """Start a timer, returns start time."""
    t = time.perf_counter()
    _current_timer.set(t)
    return t


def stop_timer(node_name: str, start: float, success: bool = True, error: str = "") -> float:
    """Stop timer and record metrics. Returns duration in ms."""
    duration_ms = (time.perf_counter() - start) * 1000

    metric = NodeMetrics(
        node_name=node_name,
        duration_ms=round(duration_ms, 1),
        success=success,
        error=error,
    )

    _metrics[node_name].append(metric)

    # Feed into perf tracker if active
    try:
        from src.core.perf_tracker import get_tracker
        tracker = get_tracker()
        if tracker:
            tracker.timings.append({
                "node": node_name,
                "duration_ms": round(duration_ms, 1),
            })
    except Exception:
        pass

    if duration_ms > 5000:
        logger.warning(f"SLOW NODE: {node_name} took {duration_ms:.0f}ms")
    else:
        logger.info(f"{node_name} completed in {duration_ms:.0f}ms")

    return duration_ms


def timed_node(node_name: str):
    """Decorator to add timing to any graph node function (even without safe_node)."""
    import functools

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            start = start_timer()
            try:
                result = func(*args, **kwargs)
                stop_timer(node_name, start, success=True)
                return result
            except Exception as e:
                stop_timer(node_name, start, success=False, error=str(e)[:100])
                raise
        return wrapper
    return decorator


def get_node_metrics(node_name: str = None) -> dict:
    """Get collected metrics for a node or all nodes."""
    if node_name:
        entries = _metrics.get(node_name, [])
        if not entries:
            return {"node": node_name, "executions": 0}

        durations = [e.duration_ms for e in entries]
        return {
            "node": node_name,
            "executions": len(entries),
            "avg_ms": round(sum(durations) / len(durations), 1),
            "max_ms": round(max(durations), 1),
            "min_ms": round(min(durations), 1),
            "failures": sum(1 for e in entries if not e.success),
        }

    # All nodes
    return {name: get_node_metrics(name) for name in _metrics}


def reset_metrics() -> None:
    """Reset all collected metrics."""
    _metrics.clear()
