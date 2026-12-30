import json
import time
from src.core.llm import get_chat_llm
from src.prompts.rca import RCA_PROMPT
from src.schemas.rca import RCAReport
from src.state.incident_state import IncidentState
from src.core.execution_events import emit_event


def _safe_service(item: dict) -> str:
    """Extract service name from evidence dict safely."""
    return item.get("service") or item.get("service_name") or "unknown"


CONFIDENCE_LABELS = {
    "high": "HIGH_CONFIDENCE",
    "medium": "MEDIUM_CONFIDENCE",
    "low": "LOW_CONFIDENCE",
}


# ──────────────────────────────────────────────────────────────────────────────
# Root Cause Decision Tree (Gap #4 Fix)
# ──────────────────────────────────────────────────────────────────────────────
def _apply_root_cause_decision_tree(evidence: list, structured_metrics: dict) -> dict:
    """Determine true root cause by eliminating symptoms."""
    findings = {
        "symptom_signals": [],
        "root_cause_candidates": [],
        "confidence_per_candidate": {},
    }
    
    # Collect evidence markers
    has_oom = any("outofmemory" in str(e).lower() for e in evidence if isinstance(e, dict))
    has_consumer_death = any(
        "consumer" in str(e).lower() and "disconnect" in str(e).lower()
        for e in evidence if isinstance(e, dict)
    )
    has_batch_event = any(
        "shareshift" in str(e).lower() or "batch" in str(e).lower()
        for e in evidence if isinstance(e, dict)
    )
    has_queue_spike = any(
        isinstance(m, dict) and m.get("signal") == "queue_depth"
        and (m.get("summary", {}).get("max", 0) or 0) > 1000
        for m in (structured_metrics or {}).values() if isinstance(m, dict)
    )
    cpu_spike = any(
        isinstance(m, dict) and m.get("signal") == "cpu"
        and (m.get("summary", {}).get("max", 0) or 0) > 80
        for m in (structured_metrics or {}).values() if isinstance(m, dict)
    )
    
    # Decision tree: eliminate symptoms, identify root cause
    if has_oom:
        findings["root_cause_candidates"].append("Memory Exhaustion (OOM)")
        findings["confidence_per_candidate"]["Memory Exhaustion (OOM)"] = 0.95
        findings["symptom_signals"].extend(["Consumer Death", "CPU Spike", "Request Timeout"])
    
    if has_batch_event and has_queue_spike and cpu_spike:
        findings["root_cause_candidates"].append("Upstream Batch Overload")
        findings["confidence_per_candidate"]["Upstream Batch Overload"] = 0.85
        if not has_oom:
            findings["symptom_signals"].extend(["Consumer Death", "Queue Backlog"])
    
    if has_consumer_death and not has_oom and not has_batch_event:
        findings["root_cause_candidates"].append("Downstream Dependency Failure")
        findings["confidence_per_candidate"]["Downstream Dependency Failure"] = 0.60
    
    if cpu_spike and not has_oom:
        findings["root_cause_candidates"].append("CPU Contention")
        findings["confidence_per_candidate"]["CPU Contention"] = 0.65
    
    # Primary root cause is highest confidence candidate
    if findings["root_cause_candidates"]:
        primary = max(
            findings["root_cause_candidates"],
            key=lambda x: findings["confidence_per_candidate"].get(x, 0)
        )
        findings["primary_root_cause"] = primary
        findings["primary_confidence"] = findings["confidence_per_candidate"][primary]
    
    return findings


# ──────────────────────────────────────────────────────────────────────────────
# Confidence Breakdown (Gap #5 Fix — Dynamic Version)
# ──────────────────────────────────────────────────────────────────────────────
def _calculate_detailed_confidence_breakdown(evidence: list, metrics: dict, findings: dict, state: dict | None = None) -> dict:
    """Calculate confidence dynamically from actual evidence quality, not static categories.

    This replaces the old category-only approach that always flagged gaps for
    missing CPU/memory/batch/correlation even when the root cause was clearly
    identified through other signals (e.g., GCP logs, K8s events, code analysis).

    The new approach:
    1. Starts with the rule-based confidence engine score (if available)
    2. Adds evidence quality signals (diversity, quantity, signal strength)
    3. Only flags REAL gaps — missing data that would change the conclusion
    4. Dynamically decrements gaps as evidence resolves them
    """
    state = state or {}
    breakdown = {
        "resource_metrics_confidence": 0.0,
        "consumer_behavior_confidence": 0.0,
        "root_cause_confidence": 0.0,
        "evidence_categories": {},
        "gaps_identified": [],
        "gaps_resolved": [],
    }

    # ── 1. Evidence quality scoring (replaces static category checks) ─────────

    # Signal strength: do we have root-cause-class signals?
    from src.incidents.incident_config import ROOT_CAUSE_SIGNALS
    root_signals = ROOT_CAUSE_SIGNALS
    evidence_signals = set()
    for e in evidence:
        if isinstance(e, dict):
            sig = (e.get("signal_type") or e.get("signal") or e.get("failure_category") or "").lower()
            evidence_signals.add(sig)

    has_root_signal = bool(evidence_signals & root_signals)
    has_any_signal = len(evidence_signals) > 0

    # Source diversity: how many different agents/sources contributed?
    sources = set()
    for e in evidence:
        if isinstance(e, dict):
            src = e.get("agent") or e.get("source") or ""
            if src:
                sources.add(src.lower())
    source_count = len(sources)

    # Evidence quantity
    evidence_count = len([e for e in evidence if isinstance(e, dict)])

    # Temporal coverage: do we have timestamps?
    has_timestamps = any(
        isinstance(e, dict) and e.get("timestamp")
        for e in evidence
    )

    # Resource metrics (still useful but not mandatory)
    has_cpu = any(
        isinstance(m, dict) and m.get("signal") == "cpu"
        for m in (metrics or {}).values()
    )
    has_memory = any(
        isinstance(m, dict) and m.get("signal") == "memory"
        for m in (metrics or {}).values()
    )

    # Consumer/queue evidence
    has_consumer_logs = any(
        "consumer" in str(e).lower() for e in evidence if isinstance(e, dict)
    )
    has_queue_data = any(
        "queue" in str(e).lower() for e in evidence if isinstance(e, dict)
    )
    has_exception_trace = any(
        "exception" in str(e).lower() or "stacktrace" in str(e).lower()
        for e in evidence if isinstance(e, dict)
    )

    # ── 2. Use confidence engine result if available ──────────────────────────

    confidence_result = state.get("confidence_result") or {}
    engine_score = confidence_result.get("score", 0.0)
    engine_reasons = confidence_result.get("reasons") or []
    engine_penalties = confidence_result.get("penalties") or []

    # ── 3. Compute dynamic weighted score ─────────────────────────────────────

    # Base: start from confidence engine if available, else compute from evidence
    if engine_score > 0:
        base_score = engine_score
    else:
        # Fallback: compute from evidence properties
        base_score = 0.20  # minimum if we have any evidence

        # Root-cause signal found: +0.25
        if has_root_signal:
            base_score += 0.25

        # Multiple sources agree: +0.15
        if source_count >= 3:
            base_score += 0.15
        elif source_count >= 2:
            base_score += 0.10

        # Strong evidence quantity: +0.10
        if evidence_count >= 5:
            base_score += 0.10
        elif evidence_count >= 3:
            base_score += 0.05

        # Timestamps available: +0.10
        if has_timestamps:
            base_score += 0.10

        # Resource metrics available: +0.10
        if has_cpu or has_memory:
            base_score += 0.10

    # ── 4. Dynamic gap identification ─────────────────────────────────────────
    # Only flag gaps that are ACTIONABLE — missing data that could change the RCA

    gaps: list[str] = []
    resolved: list[str] = []

    # Gap: No root-cause signal at all (only symptoms/noise)
    if not has_root_signal and not has_any_signal:
        gaps.append("No root-cause signal identified in evidence")
    elif has_root_signal:
        resolved.append("Root-cause signal identified")

    # Gap: Single source only — low corroboration
    if source_count <= 1 and evidence_count > 0:
        gaps.append("Single evidence source — no cross-agent corroboration")
    elif source_count >= 2:
        resolved.append(f"Multi-source corroboration ({source_count} sources)")

    # Gap: No timestamps — cannot establish temporal ordering
    if not has_timestamps and evidence_count > 0:
        gaps.append("No timestamps on evidence — temporal ordering unavailable")
    elif has_timestamps:
        resolved.append("Timeline evidence available")

    # Gap: Consumer death without resource cause (from failure_chain)
    failure_chain = state.get("failure_chain") or {}
    chain_gaps = failure_chain.get("chain_gaps") or []
    for cg in chain_gaps:
        if "CONSUMER_DEATH_WITHOUT_CAUSE" in cg:
            gaps.append("Consumer death without identified upstream cause")
        elif "RETRY_STORM_WITHOUT_CAUSE" in cg:
            gaps.append("Retry storm without identified trigger")
        elif "WEAK_ROOT_CAUSE" in cg:
            gaps.append("Weak root-cause signal — may be noise")

    # Resolved: specific confirmations
    if has_consumer_logs and has_queue_data:
        resolved.append("Consumer behavior evidence available")
    if has_exception_trace:
        resolved.append("Exception traces captured")
    if has_cpu and has_memory:
        resolved.append("Resource metrics (CPU + memory) available")

    breakdown["gaps_identified"] = gaps
    breakdown["gaps_resolved"] = resolved

    # ── 5. Adjust score based on gaps ─────────────────────────────────────────

    # Each unresolved gap penalizes slightly
    gap_penalty = len(gaps) * 0.05
    # Each resolution boosts slightly
    resolution_bonus = min(0.15, len(resolved) * 0.03)

    weighted_score = min(1.0, max(0.0, base_score - gap_penalty + resolution_bonus))

    # ── 6. Populate category scores for backward compatibility ────────────────

    breakdown["resource_metrics_confidence"] = sum([
        0.35 if has_cpu else 0,
        0.35 if has_memory else 0,
        0.25 if has_timestamps else 0,
    ]) + 0.05

    breakdown["consumer_behavior_confidence"] = sum([
        0.40 if has_consumer_logs else 0,
        0.35 if has_queue_data else 0,
        0.25 if has_exception_trace else 0,
    ])

    breakdown["root_cause_confidence"] = 0.80 if has_root_signal else 0.20

    breakdown["evidence_categories"] = {
        "resource_metrics": {"has_cpu": has_cpu, "has_memory": has_memory, "has_timeline": has_timestamps},
        "consumer_behavior": {"has_consumer_logs": has_consumer_logs, "has_queue_data": has_queue_data, "has_exception_trace": has_exception_trace},
        "signal_quality": {"has_root_signal": has_root_signal, "source_count": source_count, "evidence_count": evidence_count},
    }
    breakdown["weighted_score"] = round(weighted_score, 3)
    breakdown["engine_score"] = engine_score
    breakdown["engine_reasons"] = engine_reasons
    breakdown["engine_penalties"] = engine_penalties

    return breakdown


def _resolve_confidence_label(weighted_score: float, breakdown: dict) -> str:
    """Map weighted score to confidence label with degraded observability override."""
    penalties = breakdown.get("penalties_applied", {}) if breakdown else {}
    if "degraded_observability" in penalties or "missing_traces" in penalties:
        return "DEGRADED_OBSERVABILITY"
    if weighted_score >= 0.65:
        return "HIGH_CONFIDENCE"
    if weighted_score >= 0.40:
        return "MEDIUM_CONFIDENCE"
    return "LOW_CONFIDENCE"


def draft_rca_node(state: IncidentState) -> dict:
    emit_event("draft_rca", "running", reason="Generate draft RCA from evidence")
    _start = time.perf_counter()
    evidence = (
        state.get("causal_evidence")
        or state.get("normalized_evidence")
        or state.get("ranked_evidence")
        or []
    )

    evidence_registry = state.get("evidence_registry", {})

    healthy_signals = [
        e for e in evidence
        if isinstance(e, dict)
        and (
            "healthy" in str(e.get("description", "")).lower()
            or "no issue" in str(e.get("description", "")).lower()
            or "operating normally" in str(e.get("description", "")).lower()
        )
    ]

    problem_signals = [
        e for e in evidence
        if isinstance(e, dict)
        and str(e.get("severity", "")).lower() in ("high", "critical")
    ]

    conclusion_hint = (
        "Evidence indicates NO ACTIVE INCIDENT for requested service. "
        "Do not escalate unless direct high/critical evidence exists for this service."
        if healthy_signals and not problem_signals
        else "Use the evidence to determine the most likely RCA."
    )

    # Build the root cause directive from failure_chain (scored + classified)
    failure_chain = state.get("failure_chain") or {}
    primary_root = failure_chain.get("primary_root_cause") or {}
    root_cause_directive = {
        "conclusion_hint": conclusion_hint,
        "BINDING_ROOT_CAUSE": {
            "service": primary_root.get("service") or primary_root.get("service_name", ""),
            "category": primary_root.get("failure_category", ""),
            "signal": (primary_root.get("signal") or primary_root.get("description", ""))[:200],
            "score": primary_root.get("failure_score", 0),
            "role": primary_root.get("failure_role", ""),
        } if primary_root else None,
        "propagation_chain": [
            f"{_safe_service(p)}:{p.get('failure_category', '')}"
            for p in failure_chain.get("propagation_chain", [])[:5]
        ],
        "evidence_registry_ids": list(evidence_registry.keys()),
        "timeline": state.get("evidence_timeline", []),
    }
    
    # Apply root cause decision tree to classify evidence
    structured_metrics = state.get("metrics", {}) or {}
    root_cause_analysis = _apply_root_cause_decision_tree(evidence, structured_metrics)
    
    # Calculate detailed confidence breakdown with specific gaps (dynamic version)
    detailed_breakdown = _calculate_detailed_confidence_breakdown(
        evidence, structured_metrics, root_cause_analysis, state=state
    )
    
    # Override RCA conclusion with decision tree result if confidence is high
    if root_cause_analysis.get("primary_confidence", 0) > 0.70:
        root_cause_directive["DECISION_TREE_ROOT_CAUSE"] = root_cause_analysis

    llm = get_chat_llm()
    chain = RCA_PROMPT | llm.with_structured_output(RCAReport)

    # Enrich with code diff analysis if available
    code_diff_context = ""
    code_diff_analysis = state.get("code_diff_analysis") or {}
    if code_diff_analysis and code_diff_analysis.get("high_risk_mrs"):
        diff_parts = ["CODE DIFF IMPACT ANALYSIS (LLM-verified):"]
        for mr in code_diff_analysis["high_risk_mrs"]:
            diff_parts.append(
                f"- MR !{mr.get('mr_iid')}: \"{mr.get('mr_title')}\" — "
                f"RISK: {'; '.join(mr.get('risk_patterns', [])[:3])} — "
                f"Impact: {mr.get('explanation', '')} "
                f"(confidence: {mr.get('confidence', 0):.0%})"
            )
        for mr in code_diff_analysis.get("medium_risk_mrs", []):
            diff_parts.append(
                f"- MR !{mr.get('mr_iid')}: \"{mr.get('mr_title')}\" — "
                f"POSSIBLE RISK: {'; '.join(mr.get('risk_patterns', [])[:2])} "
                f"(confidence: {mr.get('confidence', 0):.0%})"
            )
        code_diff_context = "\n".join(diff_parts)

    from src.core.llm import invoke_chain_with_retry
    
    rca = invoke_chain_with_retry(chain, {
        "parsed_input": state.get("parsed_input", {}),
        "ranked_evidence": evidence,
        "fused_evidence": state.get("fused_evidence", []),
        "blast_radius": state.get("blast_radius", {}),
        "knowledge_findings": state.get("knowledge_findings", {}),
        "probable_root_cause": json.dumps(root_cause_directive, default=str)
            + ("\n\n" + code_diff_context if code_diff_context else ""),
    })

    rca_dict = rca.model_dump()

    # Use detailed confidence breakdown instead of vague labels
    weighted_score = detailed_breakdown["weighted_score"]
    breakdown = detailed_breakdown
    
    # Dynamic label — reflects actual gaps remaining, not static categories
    gap_count = len(breakdown.get("gaps_identified", []))
    resolved_count = len(breakdown.get("gaps_resolved", []))
    
    if weighted_score >= 0.75:
        label = "HIGH"
    elif weighted_score >= 0.60:
        if gap_count > 0:
            label = f"MEDIUM_GAPS={gap_count}"
        else:
            label = "MEDIUM"
    else:
        if gap_count > 0:
            label = f"LOW_CONFIDENCE_GAPS={gap_count}"
        else:
            label = "LOW"

    rca_dict["weighted_confidence_score"] = weighted_score
    rca_dict["confidence_label"] = label
    rca_dict["confidence_breakdown"] = breakdown
    rca_dict["observability_penalties"] = breakdown.get("penalties_applied", {})
    rca_dict["confidence_gaps"] = breakdown.get("gaps_identified", [])
    rca_dict["decision_tree_root_cause"] = root_cause_analysis

    # Attach code diff analysis for UI rendering
    if code_diff_analysis and code_diff_analysis.get("analyzed_count", 0) > 0:
        rca_dict["code_diff_analysis"] = code_diff_analysis

    from src.contracts.rca_contract import repair_rca_report
    rca_dict = repair_rca_report(rca_dict, state)

    _dur = (time.perf_counter() - _start) * 1000
    emit_event("draft_rca", "completed", duration_ms=_dur,
              summary=f"confidence={label}")

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_draft_rca
        trace_state = dict(state)
        trace_state["rca_report"] = rca_dict
        trace_state["confidence"] = label
        trace_draft_rca(trace_state)
    except Exception:
        pass

    return {
        "rca_report": rca_dict,
        "confidence": label,
    }
