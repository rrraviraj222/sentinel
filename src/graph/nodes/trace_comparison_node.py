"""
Trace Comparison Node
======================
Runs after: detect_t0
Runs before: dependency_pivot

Loads the FlowGoldenTrace for the reported service, compares it against
the current trace hops from GCP findings, and injects deviation evidence
items into ranked_evidence.

If no golden trace exists or no trace data is available, the node is a
no-op — it writes an empty trace_comparison and leaves ranked_evidence
unchanged.

State reads:
    gcp_findings          — source of current trace hops
    t0_candidate          — provides t0_timestamp for evidence items
    ranked_evidence       — existing evidence (new items appended)
    canonical_service_name / parsed_input.service_name

State writes:
    trace_comparison      — TraceComparison.to_dict()
    ranked_evidence       — original + new trace evidence items (appended)
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.service_intelligence.golden_trace import get_flow_golden_trace
from src.intelligence.trace.trace_comparator import compare, to_evidence_items

logger = get_logger()

_EMPTY_COMPARISON = {
    "matched": True,
    "missing_services": [],
    "extra_services": [],
    "latency_regressions": [],
    "failed_service": "",
    "first_failed_hop": "",
    "confidence": "low",
    "deviation_summary": "No golden trace comparison performed.",
}


@safe_node("trace_comparison", fallback={"trace_comparison": _EMPTY_COMPARISON})
def trace_comparison_node(state: IncidentState) -> dict:
    service = (
        state.get("canonical_service_name")
        or (state.get("parsed_input") or {}).get("service_name")
        or ""
    )

    # Load golden flow trace
    golden = get_flow_golden_trace(service) if service else None
    if golden is None:
        logger.info(f"[trace_comparison] no golden trace for service={service!r} — skipping")
        return {"trace_comparison": _EMPTY_COMPARISON}

    # Extract current trace hops from GCP findings
    current_hops = _extract_hops(state.get("gcp_findings") or {})
    if not current_hops:
        logger.info("[trace_comparison] no trace hops in gcp_findings — skipping")
        return {"trace_comparison": _EMPTY_COMPARISON}

    # Run comparison
    comparison = compare(golden, current_hops)

    logger.info(
        f"[trace_comparison] service={service} "
        f"matched={comparison.matched} "
        f"missing={comparison.missing_services} "
        f"failed_hop={comparison.failed_service} "
        f"regressions={len(comparison.latency_regressions)} "
        f"confidence={comparison.confidence}"
    )

    # Convert deviations to evidence items
    t0_ts = (state.get("t0_candidate") or {}).get("t0_timestamp") or ""
    new_evidence = to_evidence_items(comparison, reported_service=service, timestamp=t0_ts)

    # Append to existing ranked_evidence (new items go at the front — they are
    # already scored by to_evidence_items; the ranking node will re-sort)
    existing = list(state.get("ranked_evidence") or [])
    merged = new_evidence + existing

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_trace_comparison
        trace_state = dict(state)
        trace_state["trace_findings"] = current_hops
        trace_state["trace_rankings"] = new_evidence
        trace_trace_comparison(trace_state)
    except Exception:
        pass

    return {
        "trace_comparison": comparison.to_dict(),
        "ranked_evidence":  merged,
    }


def _extract_hops(gcp_findings: dict) -> list[dict]:
    """
    Extract trace hops from GCP agent findings.

    Looks for:
      - gcp_findings["trace_hops"]   (preferred — structured list)
      - gcp_findings["evidence"]     (fallback — scan for trace signal items)
    """
    # Preferred: explicit trace_hops list
    hops = gcp_findings.get("trace_hops") or []
    if hops:
        return [_normalise_hop(h) for h in hops]

    # Fallback: scan evidence items for trace signals
    evidence = gcp_findings.get("evidence") or []
    hops = []
    for ev in evidence:
        sig = (ev.get("signal_type") or ev.get("signal") or "").lower()
        if sig == "trace" or "trace" in (ev.get("summary") or "").lower():
            svc = ev.get("service") or ""
            if svc:
                hops.append({
                    "service":    svc,
                    "operation":  ev.get("operation") or "",
                    "latency_ms": float(ev.get("latency_ms") or 0.0),
                    "status":     ev.get("status") or ("error" if ev.get("severity") == "error" else "ok"),
                    "error":      ev.get("summary") or "",
                    "timestamp":  ev.get("timestamp") or "",
                })
    return hops


def _normalise_hop(h: dict) -> dict:
    return {
        "service":    (h.get("service") or "").strip(),
        "operation":  h.get("operation") or "",
        "latency_ms": float(h.get("latency_ms") or h.get("duration_ms") or 0.0),
        "status":     (h.get("status") or h.get("result") or "").lower(),
        "error":      h.get("error") or h.get("error_message") or "",
        "timestamp":  h.get("timestamp") or "",
    }
