"""Real-time findings display during investigation."""
import streamlit as st
from src.core.data_events import get_findings_buffer


def render_realtime_findings(container):
    """Display findings as they're emitted during investigation."""
    findings = get_findings_buffer()
    if not findings:
        return False
    
    with container:
        st.markdown("### 🔍 Findings Discovered")
        for finding in findings[-10:]:  # Show last 10
            title = finding.get("title", "Finding")
            desc = finding.get("description", "")
            severity = finding.get("severity", "info")
            
            icons = {"critical": "🔴", "error": "🟠", "warning": "🟡", "info": "🔵"}
            icon = icons.get(severity, "⚪")
            
            st.markdown(f"{icon} **{title}**")
            if desc:
                st.caption(desc)
    
    return True
