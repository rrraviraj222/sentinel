"""
View Mode Utilities
===================
Helper functions to manage and apply view modes effectively across the UI.

Modes:
  - simple: Minimal output, essential info only, no expandable sections
  - engineer: Full structured output with all details (DEFAULT)
  - debug: Everything + internal state inspection
"""

import streamlit as st


# ── Mode metadata ──────────────────────────────────────────────────────────

MODE_META = {
    "simple": {
        "label": "Simple",
        "description": "Essential info only. Great for quick answers.",
        "color": "#6c757d",
        "features": [
            "Direct answer",
            "Key findings only",
        ]
    },
    "engineer": {
        "label": "Engineer",
        "description": "Full structured output with evidence, timelines, debugging sections.",
        "color": "#0d6efd",
        "features": [
            "Direct answer",
            "Evidence & timelines",
            "Expandable sections",
        ]
    },
    "debug": {
        "label": "Deep Debug",
        "description": "Complete visibility with internal execution details, routing decisions, and budget metrics.",
        "color": "#dc3545",
        "features": [
            "Everything from Engineer mode",
            "Intent router state",
            "Budget tracking",
            "Evidence ranking",
        ]
    }
}


def render_mode_selector() -> str:
    """
    Render view mode selector without icons.
    Returns the selected mode.
    """
    col1, col2 = st.columns([3, 2])
    
    with col1:
        selected = st.radio(
            "View Mode",
            ["simple", "engineer", "debug"],
            format_func=lambda x: {"simple": "Simple", "engineer": "Engineer", "debug": "Deep Debug"}[x],
            horizontal=True,
            help="Control how much detail to show in investigation results",
        )
    
    with col2:
        meta = MODE_META.get(selected, {})
        st.markdown(
            f"<div style='font-size:0.75em;color:{meta.get('color', '#666')};'>"
            f"{meta.get('description', '')}</div>",
            unsafe_allow_html=True,
        )
    
    return selected


def show_mode_guide(mode: str) -> None:
    """Show a helpful guide for the current view mode."""
    if "view_mode_guide_shown" not in st.session_state:
        st.session_state.view_mode_guide_shown = {}
    
    if st.session_state.view_mode_guide_shown.get(mode):
        return
    
    meta = MODE_META.get(mode, {})
    if not meta:
        return
    
    color = meta.get("color", "#6c757d")
    st.markdown(
        f"<div style='border-left:4px solid {color};padding:10px 12px;margin:8px 0;"
        f"background:{color}11;border-radius:0 4px 4px 0;font-size:0.85em;'>"
        f"<b>{meta['label']} Mode</b><br/>"
        f"{meta['description']}<br/>"
        f"<span style='font-size:0.8em;color:#8b949e;margin-top:4px;display:block;'>"
        f"{'<br/>'.join(meta['features'])}</span>"
        f"</div>",
        unsafe_allow_html=True,
    )
    
    st.session_state.view_mode_guide_shown[mode] = True


def should_show_section(section_type: str, view_mode: str) -> bool:
    """
    Determine if a section should be shown based on view mode.
    
    section_type: 'evidence', 'timeline', 'debug', 'expandable', 'detailed'
    view_mode: 'simple', 'engineer', 'debug'
    """
    visibility_map = {
        "simple": {
            "evidence": False,
            "timeline": False,
            "debug": False,
            "expandable": False,
            "detailed": False,
            "summary": True,
            "answer": True,
            "key_finding": True,
        },
        "engineer": {
            "evidence": True,
            "timeline": True,
            "debug": False,
            "expandable": True,
            "detailed": True,
            "summary": True,
            "answer": True,
            "key_finding": True,
        },
        "debug": {
            "evidence": True,
            "timeline": True,
            "debug": True,
            "expandable": True,
            "detailed": True,
            "summary": True,
            "answer": True,
            "key_finding": True,
        }
    }
    
    return visibility_map.get(view_mode, {}).get(section_type, False)


def get_content_depth(view_mode: str) -> int:
    """
    Get max items to show based on view mode.
    Avoid flooding simple mode with 50 items.
    """
    depth_map = {
        "simple": 3,      # Show top 3 findings
        "engineer": 8,    # Show top 8 findings
        "debug": 20,      # Show all findings
    }
    return depth_map.get(view_mode, 8)


def render_mode_indicator() -> None:
    """Show current view mode badge in results area."""
    if "view_mode" not in st.session_state:
        return
    
    mode = st.session_state.view_mode
    meta = MODE_META.get(mode, {})
    color = meta.get("color", "#6c757d")
    
    st.markdown(
        f"<div style='display:inline-block;background:{color};color:#fff;"
        f"padding:3px 10px;border-radius:12px;font-size:0.75em;font-weight:600;'>"
        f"{meta.get('label')} Mode</div>",
        unsafe_allow_html=True,
    )
