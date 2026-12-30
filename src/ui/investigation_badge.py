"""
Investigation ID UI Component
===============================
Renders investigation ID badge in Streamlit with S3 debug link.

Usage:
    from src.ui.investigation_badge import render_investigation_badge
    
    with st.container():
        render_investigation_badge()
"""

import streamlit as st

def render_investigation_badge():
    """Render investigation ID badge with optional S3 link."""
    from src.core.investigation_id import get_investigation_id
    from src.core.investigation_s3 import get_investigation_s3_url
    
    inv_id = get_investigation_id()
    if not inv_id:
        return
    
    s3_url = get_investigation_s3_url()
    badge_html = f"""
    <div style="display: inline-block; padding: 8px 12px; background: #1e2938; border: 1px solid #30a46c; border-radius: 4px; font-size: 0.75em; margin-bottom: 8px; font-family: monospace;">
        <span style="color: #79c0ff;">Investigation ID:</span>
        <span style="color: #a3e635; font-weight: bold;">{inv_id}</span>
        {f'<a href="{s3_url}" target="_blank" style="margin-left: 8px; color: #58a6ff; text-decoration: none;">📂 View Logs</a>' if s3_url else ''}
    </div>
    """
    st.markdown(badge_html, unsafe_allow_html=True)

def render_investigation_id_in_response(inv_id: str = ""):
    """Render investigation ID within response text.
    
    Args:
        inv_id: Investigation ID (uses current if empty)
    """
    from src.core.investigation_id import get_investigation_id
    
    if not inv_id:
        inv_id = get_investigation_id()
    
    if inv_id:
        st.caption(f"🔍 Investigation ID: `{inv_id}`")
