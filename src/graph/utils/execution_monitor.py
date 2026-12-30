"""
Graph execution monitor.
Listens to LangGraph events and emits progress updates for real-time UI feedback.
"""

import threading
import time
from typing import Iterator, Dict, Any, Optional
from src.core.investigation_tracker import track_node_start, track_node_end, get_node_label


def monitor_graph_execution(
    stream_iterator: Iterator[Dict[str, Any]],
    investigation_id: str,
) -> Iterator[Dict[str, Any]]:
    """
    Monitor graph execution events and emit progress tracking.
    
    Args:
        stream_iterator: Iterator from graph.stream()
        investigation_id: Investigation ID for tracking
    
    Yields:
        Original stream events
    """
    
    last_node = None
    node_timings = {}
    
    for event in stream_iterator:
        # LangGraph emits events like:
        # {"node_name": {...}, "values": {...}}
        # or {"__root__": {...}}
        
        current_nodes = [k for k in event.keys() if k not in ("__root__", "__start__")]
        
        if current_nodes:
            current_node = current_nodes[0]
            
            # Node transition
            if current_node != last_node:
                if last_node and last_node in node_timings:
                    duration = time.time() - node_timings[last_node]
                    track_node_end(last_node, investigation_id)
                
                track_node_start(current_node, investigation_id)
                node_timings[current_node] = time.time()
                last_node = current_node
        
        yield event
    
    # Final node cleanup
    if last_node and last_node in node_timings:
        track_node_end(last_node, investigation_id)


def extract_node_name(event: Dict[str, Any]) -> Optional[str]:
    """Extract the executing node name from a graph event."""
    for key in event.keys():
        if key not in ("__root__", "__start__", "message"):
            return key
    return None
