"""
Trace Hooks
============
Functions called from graph nodes to populate the investigation trace.
Each function extracts relevant data from state and adds a human-readable section.

These are fire-and-forget — if tracing fails, the investigation continues unaffected.
"""
from __future__ import annotations

from src.observability.investigation_trace import get_trace
from src.common.logger import get_logger

logger = get_logger()


def _safe(fn):
    """Decorator: never let trace logging break the pipeline."""
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            logger.debug(f"[trace_hook] {fn.__name__} failed: {e}")
    return wrapper


@_safe
def trace_user_query(state: dict) -> None:
    """Log the parsed user query (after parse_input_node)."""
    trace = get_trace(state)
    parsed = state.get("parsed_input") or {}

    trace.set_metadata("service", parsed.get("service_name"))

    incident_window = state.get("incident_window")
    if incident_window:
        window_str = f"{incident_window.gcp_start()} → {incident_window.gcp_end()}"
        mode = getattr(incident_window, "mode", "unknown")
    else:
        window_str = parsed.get("time_range", "30m")
        mode = "default"

    trace.section("USER QUERY", data={
        "Raw": state.get("raw_input", ""),
        "User": state.get("user_email", "(unknown)"),
        "Service parsed": parsed.get("service_name", "(none)"),
        "Namespace": parsed.get("namespace", "(auto)"),
        "Time window": window_str,
        "Window mode": mode,
        "Symptoms": parsed.get("symptoms", []),
        "Trace IDs": parsed.get("trace_id", []),
    })


@_safe
def trace_intent_routing(state: dict, route: str, confidence: float = 0.0,
                         domain: str = "", duration_s: float = 0.0) -> None:
    """Log intent routing decision."""
    trace = get_trace(state)
    trace.section("INTENT ROUTING", data={
        "Route": route,
        "Domain": domain or state.get("target_domain", "mixed"),
        "Confidence": confidence,
        "Investigation mode": state.get("investigation_mode", ""),
    }, duration_s=duration_s)


@_safe
def trace_environment_context(state: dict) -> None:
    """Log resolved environment context."""
    trace = get_trace(state)
    env = state.get("environment_context") or {}
    trace.section("ENVIRONMENT CONTEXT", data={
        "Region": state.get("resolved_region", env.get("region", "")),
        "Cluster": state.get("resolved_cluster", env.get("cluster", "")),
        "Namespace": state.get("resolved_namespace", ""),
        "Source": state.get("environment_resolution_source", ""),
    })


@_safe
def trace_entity_resolution(state: dict) -> None:
    """Log entity resolution results."""
    trace = get_trace(state)
    trace.section("ENTITY RESOLUTION", data={
        "Input": state.get("original_user_service_input", ""),
        "Resolved": state.get("canonical_service_name", ""),
        "K8s name": state.get("resolved_k8s_name", ""),
        "GitLab name": state.get("resolved_gitlab_name", ""),
        "Confidence": state.get("entity_resolution_confidence", 0.0),
        "Status": state.get("entity_resolution_status", ""),
        "Reason": state.get("entity_resolution_reason", ""),
    })


@_safe
def trace_service_profile(state: dict) -> None:
    """Log service profile results."""
    trace = get_trace(state)
    profiles = state.get("service_profiles") or {}
    service = state.get("canonical_service_name") or ""

    profile = profiles.get(service, {})
    if not profile:
        trace.section("SERVICE PROFILE", data={"Status": "skipped (no profile built)"})
        return

    deps = profile.get("critical_dependencies", {})
    deps_display = {
        k: f"{v.get('criticality', 'none').upper()} — {v.get('reason', '')}"
        for k, v in deps.items() if v.get("used")
    }
    unused = [k for k, v in deps.items() if not v.get("used")]

    trace.section("SERVICE PROFILE", data={
        "Role": profile.get("role", "unknown"),
        "Source": profile.get("source", ""),
        "Dependencies (active)": deps_display or "(none detected)",
        "Dependencies (inactive)": ", ".join(unused) if unused else "(all used)",
    })


@_safe
def trace_component_resolution(state: dict, duration_s: float = 0.0) -> None:
    """Log component resolution results."""
    trace = get_trace(state)
    comp = state.get("component_resolution") or {}

    trace.section("COMPONENT RESOLUTION", data={
        "Source": comp.get("source", ""),
        "Components": comp.get("components", []),
        "Query names": comp.get("query_names", []),
        "Inventory": comp.get("inventory_summary", ""),
        "Multi-container pods": comp.get("multi_container_pods", []),
        "Ambiguous": comp.get("ambiguous_matches", []),
    }, duration_s=duration_s)


@_safe
def trace_topology(state: dict) -> None:
    """Log topology and dependency map data."""
    trace = get_trace(state)
    dep_pivot = state.get("dependency_pivot_result") or {}
    runtime_graph = state.get("runtime_dependency_graph") or {}

    edges = runtime_graph.get("edges", [])
    service = state.get("canonical_service_name") or ""
    upstreams = [e.get("from", "") for e in edges if e.get("to") == service]
    downstreams = [e.get("to", "") for e in edges if e.get("from") == service]

    trace.section("TOPOLOGY & DEPENDENCIES", data={
        "Upstreams (who calls us)": upstreams or "(none discovered)",
        "Downstreams (we call)": downstreams or "(none discovered)",
        "Total edges": len(edges),
        "Confidence": runtime_graph.get("confidence", 0.0),
    })


@_safe
def trace_log_prefetch(state: dict, duration_s: float = 0.0) -> None:
    """Log BigQuery prefetch results."""
    trace = get_trace(state)
    log_cache = state.get("log_cache") or {}

    if not log_cache.get("entries"):
        trace.section("LOG PREFETCH", data={
            "Status": "skipped or unavailable",
            "Source": log_cache.get("source", "none"),
        })
        return

    trace.section("LOG PREFETCH — BigQuery", data={
        "Source": log_cache.get("source", ""),
        "Rows fetched": log_cache.get("total_entries", 0),
        "Service": log_cache.get("service", ""),
        "Namespace": log_cache.get("namespace", ""),
        "Window": log_cache.get("window", {}),
        "Fetch time": f"{log_cache.get('fetch_time_s', 0)}s",
    }, duration_s=duration_s)


@_safe
def trace_t0_detection(state: dict, t0_context: dict, duration_s: float = 0.0) -> None:
    """Log T0 detection results from the t0_root_candidate_node."""
    trace = get_trace(state)

    if not t0_context or not t0_context.get("success"):
        trace.section("T0 DETECTION", data={
            "Status": "FAILED",
            "Reason": t0_context.get("reason", "unknown") if t0_context else "no context",
        })
        return

    t0_analysis = t0_context.get("t0_analysis") or {}
    fused = t0_context.get("fused_results") or []

    # Sampling info
    broad_count = t0_context.get("broad_event_count", 0)
    metric_count = t0_context.get("metric_event_count", 0)
    focused_count = t0_context.get("focused_event_count", 0)

    data = {
        "T0 timestamp": t0_analysis.get("t0", "(none)"),
        "First abnormal service": t0_analysis.get("first_abnormal_service", ""),
        "First abnormal signal": t0_analysis.get("first_abnormal_signal", ""),
        "Confidence": t0_analysis.get("confidence", 0),
        "Broad events analyzed": broad_count,
        "Metric events": metric_count,
        "Focused events (adaptive)": focused_count,
        "Adaptive window": f"{t0_analysis.get('adaptive_window_minutes', '?')} min",
        "Adaptive confidence": t0_analysis.get("adaptive_confidence", 0),
    }

    # Ranked services
    ranked = t0_analysis.get("ranked_services") or []
    if ranked:
        data["Ranked services"] = [
            {"service": r["service"], "score": round(r["score"], 3), "signals": r.get("signals", [])}
            for r in ranked[:5]
        ]

    # Precursor chain
    precursors = t0_analysis.get("precursor_events") or []
    if precursors:
        data["Precursor chain"] = [
            {
                "time": e.get("timestamp", "")[:19],
                "service": e.get("service", ""),
                "signal": e.get("signal_type", ""),
            }
            for e in precursors[:10]
        ]

    # Fused results
    if fused:
        data["Probable root cause"] = fused[0].get("service", "")
        data["Root cause confidence"] = fused[0].get("final_confidence", 0)

    trace.section("T0 DETECTION (summary)", data=data, duration_s=duration_s)


@_safe
def trace_t0_detailed(state: dict, *,
                      scope: dict = None,
                      sampling: dict = None,
                      signal_classification: dict = None,
                      bucketing: dict = None,
                      spike_detection: dict = None,
                      precursor_chain: list = None,
                      adaptive_windows: list = None,
                      trace_correlation: dict = None,
                      boosted_candidates: list = None,
                      evidence_fusion: dict = None) -> None:
    """
    Log FULL detailed T0 investigation data — called from inside investigate_incident_t0().
    This provides the complete picture: every number, every decision.
    """
    trace = get_trace(state)

    # 1. Scope
    if scope:
        trace.section("T0: SCOPE & WINDOW", data=scope)

    # 2. Stratified Sampling
    if sampling:
        trace.section("T0: STRATIFIED SAMPLING", data=sampling)

    # 3. Signal Classification (post-LLM)
    if signal_classification:
        trace.section("T0: SIGNAL CLASSIFICATION", data=signal_classification)

    # 4. Per-service bucketing
    if bucketing:
        trace.section("T0: BUCKETING", data=bucketing)

    # 5. Spike detection
    if spike_detection:
        trace.section("T0: SPIKE DETECTION", data=spike_detection)

    # 6. Precursor chain
    if precursor_chain:
        trace.section("T0: PRECURSOR CHAIN", data={
            "Count": len(precursor_chain),
            "Chain": precursor_chain[:15],
        })

    # 7. Adaptive window attempts
    if adaptive_windows:
        trace.section("T0: ADAPTIVE WINDOW", data={
            "Attempts": adaptive_windows,
        })

    # 8. Trace correlation
    if trace_correlation:
        trace.section("T0: TRACE CORRELATION", data=trace_correlation)

    # 9. Boosted candidates
    if boosted_candidates:
        trace.section("T0: BOOSTED CANDIDATES", data={
            "Candidates": boosted_candidates[:10],
        })

    # 10. Evidence fusion
    if evidence_fusion:
        trace.section("T0: EVIDENCE FUSION", data=evidence_fusion)


@_safe
def trace_agent_findings(state: dict, agent: str, finding_count: int = 0,
                         duration_s: float = 0.0) -> None:
    """Log agent execution summary with actual evidence details."""
    trace = get_trace(state)
    findings_key = f"{agent}_findings"
    findings = state.get(findings_key) or {}

    evidence_count = 0
    evidence_items = []
    if isinstance(findings, dict):
        items = findings.get("evidence", findings.get("items", []))
        evidence_count = len(items)
        # Include top 5 evidence items
        for item in items[:5]:
            if isinstance(item, dict):
                evidence_items.append({
                    "signal": item.get("signal_type", item.get("signal", "")),
                    "service": item.get("service", ""),
                    "severity": item.get("severity", ""),
                    "summary": (item.get("summary", item.get("message", "")))[:100],
                })

    data = {
        "Findings count": finding_count or evidence_count,
        "Status": "completed" if findings else "no data",
    }
    if evidence_items:
        data["Top evidence"] = evidence_items

    # Include any specific signals found
    if isinstance(findings, dict):
        if findings.get("root_cause"):
            data["Root cause identified"] = str(findings["root_cause"])[:150]
        if findings.get("summary"):
            data["Summary"] = str(findings["summary"])[:200]

    trace.section(f"AGENT: {agent.upper()}", data=data, duration_s=duration_s)


@_safe
def trace_evidence_ranking(state: dict) -> None:
    """Log evidence ranking summary."""
    trace = get_trace(state)
    ranked = state.get("ranked_evidence") or []
    trace.section("EVIDENCE RANKING", data={
        "Total ranked items": len(ranked),
        "Top 5": [
            {
                "source": e.get("source", ""),
                "signal": e.get("signal_type", ""),
                "service": e.get("service", ""),
                "score": e.get("relevance_score", 0),
            }
            for e in ranked[:5]
        ] if ranked else "(none)",
    })


@_safe
def trace_detect_t0_node(state: dict) -> None:
    """Log the post-evidence T0 detection (detect_t0_node, not t0_root_candidate)."""
    trace = get_trace(state)
    t0_candidate = state.get("t0_candidate") or {}

    if not t0_candidate:
        trace.section("POST-EVIDENCE T0", data={"Status": "no result"})
        return

    trace.section("POST-EVIDENCE T0", data={
        "T0 timestamp": t0_candidate.get("t0_timestamp", ""),
        "T0 service": t0_candidate.get("t0_service", ""),
        "T0 signal": t0_candidate.get("t0_signal", ""),
        "Confidence": t0_candidate.get("confidence", ""),
        "Confidence score": t0_candidate.get("confidence_score", 0),
        "Reason": t0_candidate.get("reason", "")[:200],
        "Supporting evidence": len(t0_candidate.get("supporting_evidence", [])),
    })


@_safe
def trace_dependency_pivot(state: dict) -> None:
    """Log dependency pivot results."""
    trace = get_trace(state)
    pivot = state.get("dependency_pivot_result") or {}

    if not pivot:
        trace.section("DEPENDENCY PIVOT", data={"Status": "skipped or no data"})
        return

    trace.section("DEPENDENCY PIVOT", data={
        "Root service": pivot.get("root_service", ""),
        "Causal chain": pivot.get("causal_chain", []),
        "Pivot confidence": pivot.get("confidence", 0),
        "Pivots performed": pivot.get("pivots_performed", 0),
    })


@_safe
def trace_trace_comparison(state: dict) -> None:
    """Log trace comparison results."""
    trace = get_trace(state)
    trace_findings = state.get("trace_findings") or []
    trace_rankings = state.get("trace_rankings") or []

    trace.section("TRACE CORRELATION", data={
        "Trace events found": len(trace_findings),
        "Grouped traces": len(trace_rankings),
        "Top traces": [
            {
                "trace_id": r.get("trace_id", "")[:16],
                "root_service": (r.get("analysis") or {}).get("root_cause", {}).get("service", ""),
                "score": (r.get("analysis") or {}).get("root_cause", {}).get("score", 0),
            }
            for r in trace_rankings[:5]
        ] if trace_rankings else "(none)",
    })


@_safe
def trace_review_board(state: dict) -> None:
    """Log review board consensus results."""
    trace = get_trace(state)
    # Review board may store its result in reflection_feedback or similar
    reflection = state.get("reflection_feedback") or {}

    trace.section("REVIEW BOARD", data={
        "Verdict": reflection.get("verdict", "unknown"),
        "Reason": reflection.get("reason", "")[:200],
        "Score": reflection.get("score", 0),
    })


@_safe
def trace_evidence_fusion(state: dict) -> None:
    """Log evidence fusion results."""
    trace = get_trace(state)
    fused = state.get("fused_evidence") or []

    if not fused:
        trace.section("EVIDENCE FUSION", data={"Status": "no fused evidence"})
        return

    trace.section("EVIDENCE FUSION", data={
        "Fused items": len(fused),
        "Top fused": [
            {
                "source": f.get("source", ""),
                "issue": (f.get("issue", ""))[:100],
                "confidence": f.get("confidence", f.get("final_confidence", "")),
            }
            for f in fused[:5]
        ],
        "Probable root cause": state.get("probable_root_cause", ""),
    })


@_safe
def trace_confidence(state: dict) -> None:
    """Log confidence scoring."""
    trace = get_trace(state)
    breakdown = state.get("confidence_breakdown") or {}
    weighted = state.get("weighted_confidence_score", 0.0)

    trace.section("CONFIDENCE SCORING", data={
        "Weighted score": weighted,
        "Gaps identified": breakdown.get("gaps_identified", []),
        "Gaps resolved": breakdown.get("gaps_resolved", []),
        "Engine score": breakdown.get("engine_score", 0),
    })


@_safe
def trace_draft_rca(state: dict) -> None:
    """Log draft RCA generation."""
    trace = get_trace(state)
    rca = state.get("rca_report") or {}
    final_answer = state.get("final_answer") or {}

    root_cause = ""
    if isinstance(final_answer, dict):
        root_cause = final_answer.get("root_cause", "")
    elif isinstance(final_answer, str):
        root_cause = final_answer[:200]

    trace.section("DRAFT RCA", data={
        "Root cause": root_cause[:200] if root_cause else "(none)",
        "Confidence": state.get("confidence", ""),
        "Has errors": state.get("has_errors", False),
    })


@_safe
def trace_rca_quality(state: dict) -> None:
    """Log RCA quality grading."""
    trace = get_trace(state)
    grade = state.get("rca_grade") or {}
    quality_score = state.get("rca_quality_score", 0)

    trace.section("RCA QUALITY", data={
        "Quality score": quality_score,
        "Grade verdict": grade.get("verdict", ""),
        "Weak claims": state.get("weak_claims", []),
    })


@_safe
def trace_final_result(state: dict, total_time_s: float = 0.0) -> None:
    """Log the final investigation result."""
    trace = get_trace(state)

    t0_context = state.get("t0_context") or {}
    t0_candidate = state.get("t0_candidate") or {}
    parsed = state.get("parsed_input") or {}

    # Determine root cause from various sources
    root_cause_service = (
        t0_candidate.get("t0_service")
        or t0_context.get("probable_root_cause", {}).get("service", "")
        if isinstance(t0_context.get("probable_root_cause"), dict)
        else t0_context.get("first_abnormal_service", "")
    )

    # Timeline from state
    timeline = state.get("timeline") or state.get("timeline_events") or []

    # Data sources used
    sources_used = []
    if state.get("log_cache", {}).get("entries"):
        entries_count = state["log_cache"].get("total_entries", 0)
        sources_used.append(f"BigQuery logs ({entries_count} entries)")
    if state.get("gcp_findings"):
        sources_used.append("GCP Cloud Logging")
    if state.get("k8s_findings"):
        sources_used.append("Kubernetes API")
    if state.get("trace_findings") or state.get("trace_rankings"):
        trace_count = len(state.get("trace_findings") or [])
        sources_used.append(f"Distributed traces ({trace_count} events)")
    if state.get("similar_incidents"):
        sources_used.append(f"Incident memory ({len(state.get('similar_incidents', []))} matches)")

    # Confidence
    confidence = (
        state.get("confidence")
        or t0_candidate.get("confidence")
        or t0_context.get("confidence", "")
    )

    rca_report = state.get("rca_report") or {}
    has_markdown = bool(state.get("final_markdown"))

    trace.section("FINAL RESULT", data={
        "Status": "SUCCESS" if has_markdown else "INCOMPLETE",
        "Root cause service": root_cause_service,
        "Root cause signal": t0_candidate.get("t0_signal", ""),
        "Confidence": confidence,
        "Quality score": state.get("rca_quality_score", 0),
        "Timeline events": len(timeline),
        "Data sources used": sources_used,
        "Total investigation time": f"{total_time_s:.0f}s",
        "Investigation rounds": state.get("investigation_rounds", 0),
    })
