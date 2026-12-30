"""
Real-time investigation data stream visualization.
Shows actual findings, tool calls, LLM reasoning, and data discoveries as they happen.
"""

import streamlit as st
import json
from typing import Dict, Any, List, Optional
from datetime import datetime


def render_live_data_stream(
    investigation_id: str,
    elapsed_time: float,
    current_stage: str = "",
) -> None:
    """
    Render live data stream showing what's actually being discovered and processed.
    
    Displays:
    - LLM queries and reasoning
    - Tool calls (API calls to GCP, K8s, etc.)
    - Data returned from tools
    - Intermediate findings
    - Evidence being collected
    """
    
    st.markdown("### 📊 Live Investigation Data Stream")
    
    # Create tabs for different data types
    tab1, tab2, tab3, tab4, tab5 = st.tabs([
        "🔍 Findings",
        "🔧 Tool Calls",
        "💭 LLM Reasoning",
        "📈 Metrics Collected",
        "⚠️ Issues Found"
    ])
    
    # Tab 1: Actual Findings
    with tab1:
        st.markdown("""
        **Real-time findings from investigation:**
        - Error patterns detected
        - Service dependencies identified
        - Deployment changes correlating to incident
        - Performance baselines vs current state
        """)
        
        # Placeholder for findings that would be populated from graph state
        findings_container = st.container()
        with findings_container:
            st.info("Waiting for findings...")


def render_tool_call_stream(tool_calls: List[Dict[str, Any]]) -> None:
    """
    Display tool calls as they happen with inputs and outputs.
    
    Example:
    ```
    🔧 TOOL: query_gcp_logs
    INPUT: {
        "service": "order-service",
        "start_time": "2026-06-04T11:00:00Z",
        "end_time": "2026-06-04T11:15:00Z",
        "filter": "severity >= ERROR"
    }
    DURATION: 2.3s
    RESULTS: 47 error logs found
    SAMPLE:
      - 11:05:32Z ERROR order-service crashed with OOM
      - 11:06:45Z ERROR Retry failed after 3 attempts
    ```
    """
    
    st.markdown("### 🔧 Tool Calls Executed")
    
    for i, call in enumerate(tool_calls[-10:], 1):  # Show last 10
        tool_name = call.get("tool_name", "unknown")
        input_data = call.get("input", {})
        output_data = call.get("output", {})
        duration = call.get("duration", 0)
        timestamp = call.get("timestamp", "")
        
        with st.expander(f"{i}. {tool_name} ({duration:.2f}s)", expanded=False):
            col1, col2 = st.columns(2)
            
            with col1:
                st.markdown("**Input:**")
                st.json(input_data)
            
            with col2:
                st.markdown("**Output:**")
                st.json(output_data)


def render_llm_reasoning_stream(llm_calls: List[Dict[str, Any]]) -> None:
    """
    Display LLM reasoning and analysis in real-time.
    
    Example:
    ```
    💭 ANALYZING: RCA Root Cause Generation
    CONTEXT: 
      - Service: order-service
      - Timeframe: 2026-06-04 11:05:00Z to 11:15:00Z
      - Found: 47 errors, 3 restarts, CPU spike 95%
    
    REASONING:
      1. Correlation: CPU spike at 11:05:00Z matches error spike
      2. Pattern: Memory errors occur before restarts
      3. Timeline: Deployment was 5 minutes before first error
    
    HYPOTHESIS:
      Resource leak in new code version causing OOM → restart → recovery
    
    CONFIDENCE: 87%
    ```
    """
    
    st.markdown("### 💭 LLM Analysis & Reasoning")
    
    for i, llm_call in enumerate(llm_calls[-5:], 1):  # Show last 5
        analysis_type = llm_call.get("type", "Analysis")
        context = llm_call.get("context", {})
        reasoning = llm_call.get("reasoning", [])
        conclusion = llm_call.get("conclusion", "")
        confidence = llm_call.get("confidence", 0)
        
        with st.expander(f"{i}. {analysis_type}", expanded=False):
            st.markdown("**Context:**")
            st.json(context)
            
            st.markdown("**Reasoning Steps:**")
            for j, step in enumerate(reasoning, 1):
                st.write(f"{j}. {step}")
            
            st.markdown("**Conclusion:**")
            st.info(conclusion)
            
            col1, col2, col3 = st.columns(3)
            with col1:
                st.metric("Confidence", f"{confidence}%")


def render_metrics_discovered(metrics_data: Dict[str, Any]) -> None:
    """
    Display metrics being collected and their values.
    
    Example:
    ```
    METRIC: order-service service metrics (2026-06-04 11:00-11:15)
    
    CPU Utilization:
      - Normal range: 25-45%
      - Incident time: 85-98%
      - Peak: 99% at 11:05:32Z
    
    Memory Usage:
      - Normal: 512MB
      - At incident: 1.2GB
      - OOM killer triggered: Yes
    
    Request Latency:
      - Normal: 150ms (p95)
      - At incident: 2500ms (p95)
      - Errors: 100% failure rate
    
    Throughput:
      - Normal: 2500 req/s
      - At incident: Dropped to 0 req/s
    ```
    """
    
    st.markdown("### 📈 Metrics Discovered")
    
    if not metrics_data:
        st.info("Collecting metrics...")
        return
    
    for metric_name, values in metrics_data.items():
        with st.expander(f"📊 {metric_name}", expanded=False):
            if isinstance(values, dict):
                st.json(values)
            elif isinstance(values, list):
                # Create simple table
                st.write(values)
            else:
                st.write(values)


def render_issues_found(issues: List[Dict[str, Any]]) -> None:
    """
    Display issues and anomalies detected during investigation.
    
    Example:
    ```
    ⚠️ ISSUE: High error rate
    - Service: order-service
    - Timeframe: 2026-06-04 11:05:00Z - 11:12:00Z
    - Error rate: 100% (47 errors in 7 minutes)
    - Typical: <0.1%
    - Severity: Critical
    
    ⚠️ ISSUE: Memory spike
    - Process: order-service-api-xyz123
    - Memory jumped from 512MB to 1.2GB in 2 seconds
    - Root: Memory leak in new code
    - Action: Pod restarted by kubelet
    
    ⚠️ ISSUE: Deployment correlation
    - Deployment change 5 minutes before incident
    - New image: order-service:v2.3.1
    - Previous version: v2.3.0
    - Likely cause: New code has bug
    ```
    """
    
    st.markdown("### ⚠️ Issues & Anomalies")
    
    if not issues:
        st.info("No issues detected yet...")
        return
    
    for issue in issues[-10:]:  # Show last 10
        severity = issue.get("severity", "info").upper()
        issue_type = issue.get("type", "Unknown")
        description = issue.get("description", "")
        evidence = issue.get("evidence", [])
        
        # Color based on severity
        severity_color = {
            "CRITICAL": "🔴",
            "HIGH": "🟠",
            "MEDIUM": "🟡",
            "LOW": "🟢",
        }
        color = severity_color.get(severity, "⚪")
        
        with st.expander(f"{color} {severity} - {issue_type}", expanded=False):
            st.markdown(description)
            if evidence:
                st.markdown("**Evidence:**")
                for item in evidence:
                    st.write(f"- {item}")


def render_investigation_pipeline_trace(
    stages_executed: List[Dict[str, Any]],
    current_stage_index: int = -1,
) -> None:
    """
    Render complete investigation pipeline with data flow between stages.
    
    Shows:
    - Input to each stage
    - Processing happening
    - Output from each stage
    - Data flowing to next stage
    """
    
    st.markdown("### 🔄 Investigation Pipeline (Data Flow)")
    
    if not stages_executed:
        st.info("Pipeline execution starting...")
        return
    
    for i, stage in enumerate(stages_executed):
        stage_name = stage.get("name", "Unknown")
        status = stage.get("status", "pending")
        duration = stage.get("duration", 0)
        input_data = stage.get("input", {})
        output_data = stage.get("output", {})
        
        # Visual indicator
        if status == "completed":
            icon = "✅"
            color = "green"
        elif status == "running":
            icon = "⏳"
            color = "blue"
        else:
            icon = "⏱️"
            color = "gray"
        
        # Show stage
        st.markdown(f"### {icon} Stage {i+1}: {stage_name} ({duration:.2f}s)")
        
        # Show input/output if available
        col1, col2 = st.columns(2)
        with col1:
            if input_data:
                st.markdown("**Input:**")
                st.json(input_data)
        with col2:
            if output_data:
                st.markdown("**Output:**")
                st.json(output_data)
        
        # Arrow to next stage
        if i < len(stages_executed) - 1:
            st.markdown("↓")


def render_finding_cards(findings: List[Dict[str, Any]]) -> None:
    """
    Display findings as individual cards showing what was discovered.
    """
    
    if not findings:
        st.info("Findings will appear here as investigation progresses...")
        return
    
    cols = st.columns(min(2, len(findings)))
    for i, finding in enumerate(findings):
        with cols[i % len(cols)]:
            st.markdown(f"### {finding.get('title', 'Finding')}")
            st.write(finding.get('description', ''))
            
            # Show key metrics
            metrics = finding.get('metrics', {})
            if metrics:
                st.markdown("**Key Metrics:**")
                for key, value in metrics.items():
                    st.metric(key, value)


def render_compact_live_findings(
    recent_findings: List[str],
    max_items: int = 5,
) -> None:
    """
    Render compact view of recent findings for quick scanning.
    """
    
    st.markdown("### 🔍 Recent Findings")
    
    if not recent_findings:
        st.info("Analyzing...")
        return
    
    for finding in recent_findings[-max_items:]:
        st.markdown(f"- {finding}")


def render_evidence_collector(evidence_items: List[Dict[str, Any]]) -> None:
    """
    Show evidence being collected in real-time with sources and strength.
    
    Example:
    ```
    EVIDENCE COLLECTED:
    
    ✓ High Confidence (95%)
      - Error spike in GCP logs: 47 errors in 7 minutes
      - Source: GCP Cloud Logging
      - Time: 2026-06-04 11:05:00Z
    
    ✓ High Confidence (88%)
      - Pod restart triggered by kubelet
      - Source: Kubernetes API
      - Time: 2026-06-04 11:12:45Z
      - Reason: OOMKilled
    
    ✓ Medium Confidence (72%)
      - New deployment 5 minutes before incident
      - Source: GitLab CI/CD
      - Version: v2.3.1 (released 5 min ago)
    
    ✓ Medium Confidence (65%)
      - Memory usage spike in metrics
      - Source: GMP (Google Managed Prometheus)
      - Peak: 1.2GB (up from 512MB)
    ```
    """
    
    st.markdown("### 🎯 Evidence Being Collected")
    
    if not evidence_items:
        st.info("Gathering evidence...")
        return
    
    for evidence in evidence_items[-10:]:
        confidence = evidence.get("confidence", 0)
        source = evidence.get("source", "Unknown")
        description = evidence.get("description", "")
        timestamp = evidence.get("timestamp", "")
        
        # Confidence color bar
        col1, col2 = st.columns([3, 1])
        with col1:
            st.write(f"**{description}**")
            st.caption(f"Source: {source} | {timestamp}")
        with col2:
            st.metric("Confidence", f"{confidence}%")


def create_data_stream_update(
    node_name: str,
    node_data: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Transform node execution data into UI-friendly format for display.
    
    Args:
        node_name: Name of executing node
        node_data: Data from node execution
    
    Returns:
        Dict with formatted data ready for UI display
    """
    
    return {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "node": node_name,
        "tool_calls": node_data.get("tool_calls", []),
        "llm_calls": node_data.get("llm_calls", []),
        "findings": node_data.get("findings", []),
        "metrics": node_data.get("metrics", {}),
        "evidence": node_data.get("evidence", []),
        "issues": node_data.get("issues", []),
    }


def render_data_stream_summary(
    data_stream: List[Dict[str, Any]],
) -> None:
    """
    Render summary of all data collected so far.
    """
    
    st.markdown("### 📋 Data Collection Summary")
    
    # Count statistics
    col1, col2, col3, col4 = st.columns(4)
    
    total_tool_calls = sum(len(d.get("tool_calls", [])) for d in data_stream)
    total_llm_calls = sum(len(d.get("llm_calls", [])) for d in data_stream)
    total_findings = sum(len(d.get("findings", [])) for d in data_stream)
    total_evidence = sum(len(d.get("evidence", [])) for d in data_stream)
    
    with col1:
        st.metric("Tool Calls", total_tool_calls)
    with col2:
        st.metric("LLM Analyses", total_llm_calls)
    with col3:
        st.metric("Findings", total_findings)
    with col4:
        st.metric("Evidence Items", total_evidence)
