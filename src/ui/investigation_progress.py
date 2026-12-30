"""
Real-time investigation progress UI component.
Displays which node is executing with elapsed time and throughput.
"""

import streamlit as st
import time
from typing import Optional, List, Dict, Any


def render_live_node_progress(
    investigation_id: str,
    elapsed_time: float,
    current_stage: str = "",
) -> None:
    """
    Render live progress tracker showing current node and execution timeline.
    
    Args:
        investigation_id: Current investigation ID
        elapsed_time: Seconds elapsed since investigation start
        current_stage: Human-readable current stage label
    """
    
    col1, col2, col3 = st.columns([2, 1, 1])
    
    with col1:
        st.markdown(f"**Current Stage**: {current_stage or 'Running...'}")
    
    with col2:
        st.markdown(f"**Time**: {elapsed_time:.1f}s")
    
    with col3:
        if elapsed_time > 0:
            st.markdown(f"⏱️ __{elapsed_time:.0f}s elapsed__")
    
    # Progress bar (indeterminate, shows investigation is active)
    st.progress(value=0.5, text="Investigation in progress...")


def render_investigation_timeline(
    completed_nodes: List[Dict[str, Any]],
    current_node: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Render timeline of completed nodes with execution times.
    
    Args:
        completed_nodes: List of completed node progress dicts
        current_node: Current executing node progress dict
    """
    
    if not completed_nodes and not current_node:
        return
    
    st.markdown("### Execution Timeline")
    
    # Build timeline display
    timeline_items = []
    
    for node in completed_nodes:
        label = node.get("label", node.get("node", "Unknown"))
        duration = node.get("duration", "...")
        status_icon = "✓" if node.get("status") == "completed" else "✗"
        timeline_items.append(f"{status_icon} {label} ({duration})")
    
    if current_node:
        label = current_node.get("label", current_node.get("node", "Unknown"))
        duration = current_node.get("duration", "...")
        timeline_items.append(f"▶ {label} ({duration})")
    
    # Render as collapsible timeline
    with st.expander(f"Execution steps ({len(timeline_items)})", expanded=False):
        for item in timeline_items:
            st.markdown(f"- {item}")


def render_investigation_status_card(
    elapsed_time: float,
    current_stage: str = "",
    node_count: int = 0,
) -> None:
    """
    Render status card showing investigation progress.
    
    Args:
        elapsed_time: Seconds elapsed
        current_stage: Current stage name
        node_count: Number of nodes completed
    """
    
    col1, col2, col3, col4 = st.columns(4)
    
    with col1:
        st.metric("Elapsed", f"{elapsed_time:.1f}s")
    
    with col2:
        est_remaining = max(0, 120 - elapsed_time) if elapsed_time > 0 else 120
        st.metric("Estimated Remaining", f"{est_remaining:.0f}s")
    
    with col3:
        st.metric("Nodes Completed", node_count)
    
    with col4:
        throughput = node_count / elapsed_time if elapsed_time > 0 else 0
        st.metric("Throughput", f"{throughput:.2f} nodes/s")


def render_stage_breakdown(
    stages_by_type: Dict[str, List[str]],
) -> None:
    """
    Render breakdown of investigation stages by type.
    
    Args:
        stages_by_type: Dict mapping stage type to list of stages
    """
    
    with st.expander("Investigation Stages", expanded=False):
        for stage_type, stages in stages_by_type.items():
            st.markdown(f"**{stage_type}**")
            cols = st.columns(min(3, len(stages)))
            for i, stage in enumerate(stages):
                with cols[i % len(cols)]:
                    st.markdown(f"- {stage}")
