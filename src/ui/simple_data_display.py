"""
Simple real-time investigation data display for incident_app.py
Shows findings, tool calls, metrics, and issues as they appear in backend state.
"""

import streamlit as st
from typing import Dict, Any, List


def render_investigation_data_panel(backend_state: Dict[str, Any]) -> None:
    """
    Render all investigation data from backend state in real-time tabs.
    
    Args:
        backend_state: Current investigation state from graph
    """
    
    if not backend_state:
        return
    
    # Create tabs for different data types
    tab1, tab2, tab3, tab4, tab5 = st.tabs([
        "🔍 Findings",
        "🔧 Tools Called",
        "📈 Metrics",
        "⚠️ Issues",
        "💾 Evidence"
    ])
    
    # Tab 1: Findings
    with tab1:
        findings = backend_state.get("findings", []) or []
        if findings:
            for finding in findings:
                if isinstance(finding, dict):
                    title = finding.get("title", "Finding")
                    desc = finding.get("description", "")
                    conf = finding.get("confidence", 0)
                    with st.expander(f"✓ {title} ({conf*100:.0f}% confidence)"):
                        st.write(desc)
                        if finding.get("evidence"):
                            st.markdown("**Evidence:**")
                            for e in finding["evidence"]:
                                st.write(f"- {e}")
        else:
            st.info("No findings yet...")
    
    # Tab 2: Tool Calls
    with tab2:
        # Extract tool calls from agent findings
        tools_found = []
        
        # Check all agent findings
        for agent in ["gcp_findings", "k8s_findings", "code_findings"]:
            agent_findings = backend_state.get(agent, {})
            if isinstance(agent_findings, dict):
                # Look for tool call info
                if agent_findings.get("_agentic_result"):
                    agentic = agent_findings["_agentic_result"]
                    tool_calls = agentic.get("tool_calls", [])
                    if tool_calls:
                        tools_found.extend(tool_calls)
        
        if tools_found:
            for i, tool in enumerate(tools_found, 1):
                if isinstance(tool, dict):
                    name = tool.get("name", "Tool")
                    with st.expander(f"{i}. {name}"):
                        if tool.get("input"):
                            st.markdown("**Input:**")
                            st.json(tool["input"])
                        if tool.get("output"):
                            st.markdown("**Output:**")
                            output = tool["output"]
                            if isinstance(output, dict) and len(str(output)) > 500:
                                st.write(str(output)[:500] + "...")
                            else:
                                st.json(output) if isinstance(output, dict) else st.write(output)
        else:
            st.info("No tool calls yet...")
    
    # Tab 3: Metrics
    with tab3:
        metrics_data = {}
        
        # Extract metrics from findings
        for agent in ["gcp_findings", "k8s_findings"]:
            agent_findings = backend_state.get(agent, {})
            if isinstance(agent_findings, dict):
                if agent_findings.get("_metrics"):
                    metrics_data.update(agent_findings["_metrics"])
        
        if metrics_data:
            col1, col2 = st.columns(2)
            for i, (name, value) in enumerate(metrics_data.items()):
                with col1 if i % 2 == 0 else col2:
                    st.metric(name, value)
        else:
            st.info("No metrics collected yet...")
    
    # Tab 4: Issues
    with tab4:
        issues = backend_state.get("detected_issues", []) or []
        if issues:
            for issue in issues:
                if isinstance(issue, dict):
                    issue_type = issue.get("type", "Issue")
                    severity = issue.get("severity", "medium").upper()
                    desc = issue.get("description", "")
                    
                    severity_icon = {
                        "CRITICAL": "🔴",
                        "HIGH": "🟠",
                        "MEDIUM": "🟡",
                        "LOW": "🟢"
                    }.get(severity, "⚪")
                    
                    with st.expander(f"{severity_icon} {severity} - {issue_type}"):
                        st.write(desc)
                        if issue.get("component"):
                            st.write(f"**Component:** {issue['component']}")
                        if issue.get("recommendation"):
                            st.write(f"**Recommendation:** {issue['recommendation']}")
        else:
            st.info("No issues detected...")
    
    # Tab 5: Evidence
    with tab5:
        evidence_items = []
        
        # Collect evidence from all findings
        for agent in ["gcp_findings", "k8s_findings", "code_findings"]:
            agent_findings = backend_state.get(agent, {})
            if isinstance(agent_findings, dict):
                summary = agent_findings.get("summary", "")
                if summary:
                    evidence_items.append({
                        "source": agent.replace("_findings", "").upper(),
                        "text": summary[:200]
                    })
        
        if evidence_items:
            for item in evidence_items:
                with st.expander(f"📋 {item['source']}"):
                    st.write(item["text"])
        else:
            st.info("No evidence collected yet...")


def show_investigation_progress_simple(backend_state: Dict[str, Any], elapsed_time: float) -> None:
    """
    Show simple progress metrics without needing external tracking.
    Just uses backend state directly.
    
    Args:
        backend_state: Current investigation state
        elapsed_time: Seconds elapsed since start
    """
    
    col1, col2, col3 = st.columns(3)
    
    with col1:
        # Count findings
        findings = backend_state.get("findings", []) or []
        st.metric("Findings", len(findings))
    
    with col2:
        # Count issues
        issues = backend_state.get("detected_issues", []) or []
        st.metric("Issues", len(issues))
    
    with col3:
        st.metric("Elapsed", f"{elapsed_time:.0f}s")
