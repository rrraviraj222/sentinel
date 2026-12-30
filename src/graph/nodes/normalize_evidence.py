from collections import defaultdict
from src.state.incident_state import IncidentState
from src.graph.intelligence.failure_intelligence import (
    classify_evidence_batch, build_failure_chain,
    ROOT_CAUSE, PROPAGATION, SYMPTOM, NOISE,
)
from src.intelligence.evidence.normalizer import normalize


def normalize_text(value: str) -> str:
    return (
        value.lower()
        .replace('"', "")
        .replace("'", "")
        .replace("\n", " ")
        .strip()
    )


def build_dedup_key(evidence: dict) -> tuple:
    return (
        normalize_text(evidence.get("source", "")),
        normalize_text(evidence.get("service", "")),
        normalize_text(evidence.get("signal", "")),
        normalize_text(evidence.get("description", ""))[:180],
    )


def classify_evidence_type(evidence: dict) -> str:
    """Map failure_role to legacy evidence_type for backward compat."""
    role = evidence.get("failure_role", "")
    if role == ROOT_CAUSE:
        return "root_cause"
    if role == PROPAGATION:
        return "contributing_factor"
    if role == SYMPTOM:
        return "symptom"
    if role == NOISE:
        return "observability_gap"
    signal = normalize_text(evidence.get("signal", "") or evidence.get("title", ""))
    description = normalize_text(evidence.get("description", "") or evidence.get("message", ""))
    root_keywords = ["oom", "crashloop", "deadlock", "deployment failure", "config mismatch"]
    observability_keywords = ["prometheus", "metrics unavailable", "connection refused", "gcp sink", "telemetry"]
    symptom_keywords = ["probe failed", "timeout", "5xx", "latency", "restart"]
    if any(k in signal or k in description for k in root_keywords):
        return "root_cause"
    if any(k in signal or k in description for k in observability_keywords):
        return "observability_gap"
    if any(k in signal or k in description for k in symptom_keywords):
        return "symptom"
    return "contributing_factor"


def normalize_evidence_node(state: IncidentState) -> dict:

    # ── Collect all AgentFinding dicts from state ─────────────────────────────────
    findings = [
        state.get("gcp_findings"),
        state.get("k8s_findings"),
        state.get("code_findings"),
        state.get("knowledge_findings"),
    ]
    findings = [f for f in findings if f and isinstance(f, dict)]

    fallback_service = (
        state.get("parsed_input", {}).get("service_name") or ""
    )

    # ── Normalize via intelligence layer ───────────────────────────────────────
    # Also include already-collected evidence_items (from collect_findings_node)
    # so we don't lose items that went through the old path
    existing_items = state.get("evidence_items") or []
    normalized = normalize(findings, fallback_service=fallback_service)

    # Merge: existing items first (already deduped by collect_findings), then new
    merged_keys: set[tuple] = set()
    deduped: list[dict] = []
    for item in existing_items + normalized:
        key = build_dedup_key(item)
        if key in merged_keys:
            continue
        merged_keys.add(key)
        deduped.append(item)

    # ── Failure Intelligence classification ────────────────────────────────────
    component_resolution = state.get("component_resolution") or {}
    classified = classify_evidence_batch(deduped, component_resolution=component_resolution)

    # Optional enrichments (never block normalization)
    try:
        from src.graph.intelligence.signal_adapters import extract_all_signals
        for sig in (extract_all_signals(state) or []):
            ev = {
                "service":          sig.get("service", ""),
                "signal":           " | ".join(sig.get("evidence", []))[:200],
                "description":      " | ".join(sig.get("evidence", []))[:200],
                "timestamp":        sig.get("timestamp", ""),
                "source":           "signal_adapter",
                "failure_category": sig.get("category", ""),
                "failure_role":     sig.get("role", ""),
                "failure_score":    sig.get("confidence", 0.5),
                "failure_reason":   "signal_adapter",
                "evidence_type":    "root_cause" if sig.get("role") == ROOT_CAUSE else "contributing_factor",
            }
            classified.append(ev)
    except Exception:
        pass

    try:
        from src.graph.intelligence.service_criticality import get_or_build_profile, apply_criticality_to_batch
        svc = (state.get("parsed_input") or {}).get("service_name", "")
        if svc:
            profile = get_or_build_profile(svc, state)
            classified = apply_criticality_to_batch(classified, profile)
            state["service_criticality_profile"] = profile
    except Exception:
        pass

    try:
        from src.graph.intelligence.feedback_learning import apply_feedback_adjustments
        svc = (state.get("parsed_input") or {}).get("service_name", "")
        if svc:
            classified = apply_feedback_adjustments(classified, svc)
    except Exception:
        pass

    for item in classified:
        item["evidence_type"] = classify_evidence_type(item)

    failure_chain = build_failure_chain(classified)

    grouped = defaultdict(list)
    for item in classified:
        grouped[item.get("service", "unknown")].append(item)

    coverage = {}
    try:
        from src.graph.intelligence.evidence_coverage import validate_evidence_coverage
        from src.graph.intelligence.evidence_planner import build_evidence_plan
        parsed = state.get("parsed_input") or {}
        svc = parsed.get("service_name", "")
        if svc:
            plan = build_evidence_plan(
                service_name=svc,
                gcp_names=parsed.get("gcp_names", []),
                symptoms=parsed.get("symptoms", []),
                existing_findings=state.get("gcp_findings") or {},
                criticality_profile=state.get("service_criticality_profile"),
            )
            coverage = validate_evidence_coverage(
                evidence_plan=plan,
                executed_queries=(state.get("evidence_coverage") or {}).get("executed_queries", []),
                state={**state, "failure_chain": failure_chain},
            )
    except Exception:
        pass

    return {
        "normalized_evidence": classified,
        "evidence_by_service": dict(grouped),
        "failure_chain":       failure_chain,
        "evidence_coverage":   coverage,
    }
