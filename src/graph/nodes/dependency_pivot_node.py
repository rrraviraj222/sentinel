"""
Dependency Pivot Node
======================
Runs after: detect_t0
Runs before: trace_analysis

Delegates to intelligence/dependency/pivot.py (pure function).

Reads from state:
- t0_candidate       (from detect_t0_node)
- ranked_evidence    (from evidence_ranking_node)
- timeline_events    (from timeline_builder_node)
- k8s/gcp/code/knowledge_findings (agent outputs)
- parsed_input       (fallback for reported_service)

Writes to state:
- dependency_pivot_result  — full TODO spec output dict
- dependency_pivot_service — root_service (backward compat)
- dependency_causal_chain  — causal_chain list (backward compat)
- probable_root_cause      — updated if pivot found a stronger service
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.dependency.pivot import pivot
from src.core.node_events import node_started, node_completed
from src.core.event_stream import Stage

logger = get_logger()


@safe_node("dependency_pivot", fallback={"dependency_pivot_result": {}})
def dependency_pivot_node(state: IncidentState) -> dict:
    run_id = state.get("run_id") or ""
    node_started(run_id, Stage.DEPENDENCY_PIVOT, "Checking dependency chain for root service")
    t0_candidate = state.get("t0_candidate") or {}

    # Fallback: if t0_candidate has no service, use parsed_input
    if not t0_candidate.get("t0_service"):
        parsed = state.get("parsed_input") or {}
        reported = (
            state.get("canonical_service_name")
            or parsed.get("service_name")
            or ""
        )
        if reported and reported != "unknown":
            t0_candidate = {**t0_candidate, "t0_service": reported}

    ranked_evidence = state.get("ranked_evidence") or []
    timeline = state.get("timeline_events") or state.get("timeline") or []
    agent_findings = [
        f for f in [
            state.get("k8s_findings"),
            state.get("gcp_findings"),
            state.get("code_findings"),
            state.get("knowledge_findings"),
        ]
        if f and isinstance(f, dict)
    ]

    result = pivot(
        t0_candidate=t0_candidate,
        ranked_evidence=ranked_evidence,
        timeline=timeline,
        agent_findings=agent_findings,
        dependency_map=None,  # auto-load from disk
    )

    root_service = result.get("root_service") or ""
    reported_service = result.get("reported_service") or ""
    pivot_count = result.get("pivot_count", 0)

    logger.info(
        f"[dependency_pivot] reported={reported_service} "
        f"root={root_service} "
        f"pivots={pivot_count} "
        f"confidence={result.get('confidence')}"
    )

    node_completed(
        run_id, Stage.DEPENDENCY_PIVOT,
        f"Pivot: {reported_service} -> {root_service} ({pivot_count} hop(s), {result.get('confidence')} confidence)"
        if pivot_count > 0 else f"No pivot — root service: {root_service or reported_service}",
        metadata={"root_service": root_service, "pivot_count": pivot_count,
                  "confidence": result.get("confidence") or ""},
    )

    # Update probable_root_cause if we found a stronger upstream service
    probable_rc = state.get("probable_root_cause") or ""
    global_t0 = None

    if pivot_count > 0 and root_service and root_service != reported_service:
        chain = result.get("causal_chain") or []
        root_summary = next(
            (c.get("summary") for c in chain if c.get("service") == root_service), ""
        )
        probable_rc = (
            f"{root_service}: {root_summary}" if root_summary
            else f"{root_service} (identified via dependency pivot)"
        )

        # Improvement 2: Post-pivot T0 re-evaluation — re-run T0 on root service evidence
        ranked = state.get("ranked_evidence") or []
        root_evidence = [
            ev for ev in ranked
            if ev.get("service") == root_service
        ]

        if root_evidence:
            try:
                from src.intelligence.t0.detector import detect as detect_t0
                timeline_ev = state.get("timeline_events") or state.get("timeline") or []
                root_agent_findings = [
                    f for f in [
                        state.get("k8s_findings"),
                        state.get("gcp_findings"),
                        state.get("code_findings"),
                    ]
                    if f and isinstance(f, dict)
                    and f.get("called_service") == root_service
                ]

                root_t0 = detect_t0(
                    ranked_evidence=root_evidence,
                    timeline=timeline_ev,
                    agent_findings=root_agent_findings,
                    structured_metrics=state.get("metrics") or {},
                    trace_data=state.get("trace_data") or [],
                    enriched_trace=state.get("enriched_trace") or {},
                )

                current_t0 = state.get("t0_candidate") or {}
                current_ts = current_t0.get("t0_timestamp") or "9999"
                root_ts = root_t0.get("t0_timestamp") or "9999"

                if root_ts < current_ts and root_t0.get("t0_service"):
                    global_t0 = root_t0
                    logger.info(
                        f"[dependency_pivot] global T0 override: "
                        f"{current_ts} ({reported_service}) -> "
                        f"{root_ts} ({root_service})"
                    )
            except Exception as e:
                logger.warning(f"[dependency_pivot] post-pivot T0 re-eval failed: {e}")

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_dependency_pivot
        trace_state = dict(state)
        trace_state["dependency_pivot_result"] = result
        trace_dependency_pivot(trace_state)
    except Exception:
        pass

    output = {
        # Full output contract
        "dependency_pivot_result": result,
        # Backward-compat fields (used by downstream nodes)
        "dependency_pivot_service": root_service or None,
        "dependency_causal_chain":  result.get("causal_chain") or [],
        # Update probable_root_cause only if pivot found something stronger
        **({"probable_root_cause": probable_rc} if probable_rc else {}),
    }

    # Improvement 2: If we found an earlier T0 in the root service, update t0_candidate
    if global_t0:
        output["t0_candidate"] = {
            **global_t0,
            "local_t0": state.get("t0_candidate"),
            "global_t0_source": "post_pivot_reeval",
        }
        component = global_t0.get("t0_component") or global_t0.get("t0_service") or root_service
        signal = (global_t0.get("t0_signal") or "").upper()
        output["probable_root_cause"] = (
            f"{component} [{signal}]: {global_t0.get('reason', '')}"
        )

    return output
