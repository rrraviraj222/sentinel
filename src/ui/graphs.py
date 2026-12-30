"""
Graphs - Service dependency and blast radius visualizations.
=============================================================
Mermaid-based rendering via st.components.v1.iframe.
"""

import base64
import streamlit as st
import streamlit.components.v1 as st_components

from src.ui.graph_builders import build_blast_radius_mermaid, build_dependency_mermaid

_MERMAID_HTML = """
<script src="https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"></script>
<div class="mermaid" style="background:#fff;padding:16px;border-radius:8px;">
{code}
</div>
<script>mermaid.initialize({{startOnLoad:true, theme:'default'}});</script>
"""


def _render_html(html: str, height: int):
    """Render HTML using st.components.v1.iframe (replaces deprecated html)."""
    encoded = base64.b64encode(html.encode()).decode()
    src = f"data:text/html;base64,{encoded}"
    st_components.iframe(src, height=height, scrolling=True)


def render_dependency_graph(state: dict):
    """Render service dependency graph with root cause, degraded, and downstream services."""
    mermaid_code = build_dependency_mermaid(state)
    if not mermaid_code:
        st.caption("No dependency data available. Requires trace correlation or runtime topology.")
        return

    _render_html(_MERMAID_HTML.format(code=mermaid_code), height=450)

    # Edge label legend
    _render_graph_legend(state, mode="dependency")


def render_blast_radius(state: dict):
    """Render blast radius: root cause → direct impacts → indirect impacts."""
    mermaid_code = build_blast_radius_mermaid(state)

    if not mermaid_code:
        # Fallback text display
        blast = state.get("blast_radius") or {}
        if isinstance(blast, dict) and blast:
            _render_blast_text_fallback(blast, state)
        else:
            st.caption("No blast radius data available.")
        return

    _render_html(_MERMAID_HTML.format(code=mermaid_code), height=400)

    # Summary stats
    _render_blast_summary(state)
    _render_graph_legend(state, mode="blast")


def _render_graph_legend(state: dict, mode: str):
    """Render color legend and metadata below graph."""
    if mode == "dependency":
        st.markdown(
            "<div style='font-size:0.72em;color:#8b949e;margin-top:4px;'>"
            "🔴 Root Cause &nbsp; 🟡 Degraded &nbsp; 🟢 Healthy &nbsp; "
            "Edge labels show latency/error rate where available"
            "</div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            "<div style='font-size:0.72em;color:#8b949e;margin-top:4px;'>"
            "🔴 Root Cause &nbsp; 🟠 Direct Impact &nbsp; 🟡 Indirect &nbsp; 🟣 Customer Impact"
            "</div>",
            unsafe_allow_html=True,
        )


def _render_blast_summary(state: dict):
    """Show affected service count and impact confidence."""
    blast = state.get("blast_radius") or {}
    if not isinstance(blast, dict):
        return

    affected = blast.get("affected_services") or blast.get("services") or []
    customer_impact = blast.get("customer_impact") or ""
    confidence = blast.get("confidence") or state.get("weighted_confidence_score")

    cols = st.columns(3)
    with cols[0]:
        st.metric("Affected Services", len(affected))
    with cols[1]:
        if isinstance(confidence, float) and confidence <= 1:
            st.metric("Impact Confidence", f"{confidence:.0%}")
        elif confidence:
            st.metric("Impact Confidence", str(confidence))
        else:
            st.metric("Impact Confidence", "—")
    with cols[2]:
        cascading = state.get("cascading_failure_paths") or []
        st.metric("Cascade Paths", len(cascading))

    if customer_impact:
        st.warning(f"**Customer Impact:** {customer_impact}")


def _render_blast_text_fallback(blast: dict, state: dict):
    """Text-based blast radius when no mermaid graph can be built."""
    root_svc = (
        (state.get("root_cause_confidence") or {}).get("service")
        or (state.get("rca_report") or {}).get("root_cause_service")
        or state.get("active_service", "Unknown")
    )

    st.markdown(f"**Root Cause:** `{root_svc}`")

    affected = blast.get("affected_services") or blast.get("services") or []
    if affected:
        st.markdown(f"**Affected Services ({len(affected)}):**")
        for svc in affected[:12]:
            if isinstance(svc, dict):
                name = svc.get("name", svc.get("service", str(svc)))
                impact = svc.get("impact", "affected")
                severity = svc.get("severity", "medium")
                color = {"critical": "🔴", "high": "🟠", "medium": "🟡"}.get(str(severity).lower(), "🟡")
                st.markdown(f"- {color} **{name}** — {impact}")
            else:
                st.markdown(f"- 🟡 {svc}")

    if blast.get("customer_impact"):
        st.warning(f"**Customer Impact:** {blast['customer_impact']}")
