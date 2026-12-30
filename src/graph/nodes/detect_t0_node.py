"""
Detect T0 Node
===============
Runs after: normalize_evidence → evidence_ranking → (timeline built inline)
Runs before: dependency_pivot

Calls intelligence/t0/detector.py with already-collected evidence.
Writes t0_candidate to state for dependency_pivot and RCA generation.
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.t0.detector import detect

# Fallback signal priority for comparing pre-investigation T0 anchor signal strength.
# Lower number = stronger root-cause signal. Only used when post-evidence LLM priority
# is unavailable (pre_t0 comes from t0_root_candidate_node, not the LLM batch in detector.py).
from src.incidents.incident_config import get_signal_priority
_SIGNAL_PRIORITY: dict[str, int] = get_signal_priority()
from src.intelligence.timeline.builder import build as build_timeline
from src.core.node_events import node_started, node_completed
from src.core.event_stream import Stage

logger = get_logger()


@safe_node("detect_t0", fallback={"t0_candidate": {}})
def detect_t0_node(state: IncidentState) -> dict:
    run_id = state.get("run_id") or ""
    node_started(run_id, Stage.T0_DETECTED, "Detecting T0 root-cause signal")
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

    if not timeline and ranked_evidence:
        timeline = build_timeline(ranked_evidence)

    logger.info(
        f"[detect_t0] input: ranked_evidence={len(ranked_evidence)} "
        f"timeline={len(timeline)} agent_findings={len(agent_findings)}"
    )

    # Seed from pre-investigation T0 anchor (t0_root_candidate_node).
    # Post-evidence T0 can override only if it wins on >= 2 of 3 factors.
    pre_t0 = state.get("t0_context") or {}
    _CONF_MAP = {"low": 0.0, "medium": 0.5, "high": 0.8}

    pre_conf_score  = _CONF_MAP.get(pre_t0.get("confidence") or "low", 0.0)
    pre_support_len = len(pre_t0.get("fused_results") or [])
    pre_signal_pri  = _SIGNAL_PRIORITY.get(
        (pre_t0.get("t0_signal") or "unknown").lower(), 99
    )

    result = detect(
        ranked_evidence=ranked_evidence,
        timeline=timeline,
        agent_findings=agent_findings,
        structured_metrics=state.get("metrics") or {},
        trace_data=state.get("trace_data") or [],
        enriched_trace=state.get("enriched_trace") or {},
        component_resolution=state.get("component_resolution") or {},
    )

    post_conf_score  = result.get("confidence_score") or 0.0
    post_support_len = len(result.get("supporting_evidence") or [])
    post_signal_pri  = _SIGNAL_PRIORITY.get(
        (result.get("t0_signal") or "unknown").lower(), 99
    )

    if pre_t0.get("t0_timestamp"):
        # Count how many factors post-evidence wins
        post_wins = sum([
            post_conf_score  > pre_conf_score,
            post_support_len > pre_support_len,
            post_signal_pri  < pre_signal_pri,   # lower = stronger
        ])
        if post_wins >= 2:
            logger.info(
                f"[detect_t0] post-evidence overrides anchor "
                f"wins={post_wins}/3 "
                f"conf={pre_conf_score:.2f}->{post_conf_score:.2f} "
                f"support={pre_support_len}->{post_support_len} "
                f"signal_pri={pre_signal_pri}->{post_signal_pri}"
            )
        else:
            logger.info(
                f"[detect_t0] keeping pre-investigation anchor "
                f"post_wins={post_wins}/3 (need 2) "
                f"conf={pre_conf_score:.2f}->{post_conf_score:.2f} "
                f"support={pre_support_len}->{post_support_len} "
                f"signal_pri={pre_signal_pri}->{post_signal_pri}"
            )
            result = {
                "t0_timestamp":        pre_t0.get("t0_timestamp") or pre_t0.get("t0_time"),
                "t0_service":          pre_t0.get("t0_service") or pre_t0.get("probable_root_cause", ""),
                "t0_signal":           pre_t0.get("t0_signal") or pre_t0.get("signal_type", ""),
                "reason":              pre_t0.get("reason") or pre_t0.get("summary", ""),
                "confidence":          pre_t0.get("confidence") or "medium",
                "confidence_score":    pre_conf_score,
                "supporting_evidence": pre_t0.get("fused_results") or [],
            }

    t0_svc = result.get("t0_service") or ""
    t0_sig = result.get("t0_signal") or ""
    t0_comp = result.get("t0_component") or t0_svc
    conf   = result.get("confidence") or "low"
    node_completed(
        run_id, Stage.T0_DETECTED,
        f"T0: {t0_comp} [{t0_sig.upper()}] confidence={conf}" if t0_svc else "T0: no signal found",
        metadata={"t0_service": t0_svc, "t0_component": t0_comp, "t0_signal": t0_sig, "confidence": conf},
    )

    logger.info(
        f"[detect_t0] service={t0_svc} "
        f"component={t0_comp} "
        f"signal={t0_sig} "
        f"confidence={conf} "
        f"ts={result.get('t0_timestamp')}"
    )

    # Rebuild timeline with temporal roles now that T0 is established
    if ranked_evidence and result.get("t0_timestamp"):
        timeline_with_roles = build_timeline(ranked_evidence, t0_candidate=result)
    else:
        timeline_with_roles = timeline

    probable_rc = ""
    if result.get("t0_service") and result.get("t0_signal"):
        component_label = t0_comp if t0_comp != t0_svc else t0_svc
        probable_rc = (
            f"{component_label} [{result['t0_signal'].upper()}]: "
            f"{result.get('reason', '')}"
        )

    # Trace hook — post-evidence T0 detection
    try:
        from src.observability.trace_hooks import trace_detect_t0_node
        trace_state = dict(state)
        trace_state["t0_candidate"] = result
        trace_detect_t0_node(trace_state)
    except Exception:
        pass

    return {
        "t0_candidate":       result,
        "probable_root_cause": probable_rc or state.get("probable_root_cause") or "",
        "timeline_events":    timeline_with_roles,
    }
