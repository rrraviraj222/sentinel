"""
LangGraph node execution tracker.
Wraps nodes to emit progress events as they execute.
"""

from typing import Callable, Any, Optional
from functools import wraps
from src.core.investigation_tracker import track_node_start, track_node_end
from src.observability.otel_metrics import record_node_duration, increment_node_error


def create_tracking_node(node_func: Callable, node_name: str) -> Callable:
    """
    Wrap a node function to track its execution.
    
    Args:
        node_func: Original node function
        node_name: Name of the node for tracking
    
    Returns:
        Wrapped function that tracks execution
    """
    
    @wraps(node_func)
    def tracked_node(state: dict) -> dict:
        import time
        investigation_id = state.get("investigation_id", "")
        
        if investigation_id:
            track_node_start(node_name, investigation_id)
        
        start = time.perf_counter()
        try:
            result = node_func(state)
            if investigation_id:
                track_node_end(node_name, investigation_id)
            return result
        except Exception as e:
            increment_node_error(node_name)
            if investigation_id:
                track_node_end(node_name, investigation_id, str(e))
            raise
        finally:
            duration_ms = (time.perf_counter() - start) * 1000
            record_node_duration(node_name, duration_ms)
    
    return tracked_node

