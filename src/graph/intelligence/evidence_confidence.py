"""
Evidence-Weighted Confidence Scoring
======================================
Computes a weighted confidence score based on which telemetry sources
contributed evidence, penalizes missing/degraded observability, and
returns a full confidence breakdown.
"""

from collections import defaultdict
from src.common.logger import get_logger

logger = get_logger()

SOURCE_WEIGHTS = {
    "traces": 0.25,
    "k8s": 0.20,
    "metrics": 0.15,
    "logs": 0.15,
    "gitlab": 0.10,
    "historical_memory": 0.08,
    "semantic_similarity": 0.07,
}

PENALTIES = {
    "missing_telemetry": -0.12,
    "degraded_observability": -0.08,
    "missing_traces": -0.15,
}

# Map raw source labels to canonical source keys
SOURCE_ALIASES = {
    "gcp": "logs",
    "gcp_logs": "logs",
    "cloud_logging": "logs",
    "trace": "traces",
    "trace_analysis": "traces",
    "cloud_trace": "traces",
    "k8s": "k8s",
    "kubernetes": "k8s",
    "code": "gitlab",
    "gitlab": "gitlab",
    "knowledge": "historical_memory",
    "historical": "historical_memory",
    "semantic": "semantic_similarity",
    "metrics": "metrics",
    "prometheus": "metrics",
    "gmp": "metrics",
}


def compute_evidence_confidence(state: dict) -> dict:
    """Compute weighted confidence from available evidence sources.

    Returns:
        {
            "weighted_confidence_score": float,
            "confidence_breakdown": {
                "source_contributions": {...},
                "penalties_applied": {...},
                "sources_present": [...],
                "sources_missing": [...],
                "raw_weighted_score": float,
                "penalty_total": float,
            }
        }
    """
    fused = state.get("fused_evidence", []) or []
    ranked = state.get("ranked_evidence", []) or []
    trace_findings = state.get("trace_findings", []) or []
    trace_edges = state.get("runtime_trace_edges", []) or []
    historical = state.get("historical_matches", []) or []
    semantic = state.get("semantic_incidents", []) or []
    t0 = state.get("t0_context", {}) or {}
    gcp_findings = state.get("gcp_findings")
    k8s_findings = state.get("k8s_findings")

    # Determine which sources contributed
    source_evidence_count = defaultdict(int)
    source_max_confidence = defaultdict(float)

    all_items = fused + ranked
    for item in all_items:
        raw_source = (item.get("source") or "").lower().strip()
        canonical = SOURCE_ALIASES.get(raw_source)
        if not canonical:
            continue
        source_evidence_count[canonical] += 1
        conf = _extract_confidence(item)
        source_max_confidence[canonical] = max(source_max_confidence[canonical], conf)

    # Traces
    if trace_findings or trace_edges:
        source_evidence_count["traces"] = max(source_evidence_count.get("traces", 0), len(trace_edges) or len(trace_findings))
        source_max_confidence["traces"] = max(source_max_confidence.get("traces", 0), 0.7)

    # Metrics — check structured metrics from gcp_node AND t0 metric events
    structured_metrics = state.get("metrics") or {}
    metric_datapoints = sum(
        len(v) for k, v in structured_metrics.items()
        if isinstance(v, list) and k != "source"
    )
    metric_events = t0.get("metric_events", []) or []
    if metric_datapoints > 0 or metric_events:
        source_evidence_count["metrics"] = max(source_evidence_count.get("metrics", 0), metric_datapoints or len(metric_events))
        source_max_confidence["metrics"] = max(source_max_confidence.get("metrics", 0), 0.7 if metric_datapoints > 0 else 0.6)

    # Historical memory
    if historical:
        source_evidence_count["historical_memory"] = max(source_evidence_count.get("historical_memory", 0), len(historical))
        best_sim = max((h.get("similarity_score", 0) for h in historical), default=0)
        source_max_confidence["historical_memory"] = max(source_max_confidence.get("historical_memory", 0), best_sim)

    # Semantic similarity
    if semantic:
        source_evidence_count["semantic_similarity"] = max(source_evidence_count.get("semantic_similarity", 0), len(semantic))
        best_sim = max((s.get("similarity", s.get("score", 0)) for s in semantic), default=0)
        source_max_confidence["semantic_similarity"] = max(source_max_confidence.get("semantic_similarity", 0), best_sim)

    # K8s presence
    if k8s_findings:
        source_evidence_count["k8s"] = max(source_evidence_count.get("k8s", 0), 1)
        source_max_confidence["k8s"] = max(source_max_confidence.get("k8s", 0), 0.5)

    # GCP/logs presence
    if gcp_findings:
        source_evidence_count["logs"] = max(source_evidence_count.get("logs", 0), 1)
        source_max_confidence["logs"] = max(source_max_confidence.get("logs", 0), 0.5)

    # Compute weighted score
    sources_present = [s for s in SOURCE_WEIGHTS if source_evidence_count.get(s, 0) > 0]
    sources_missing = [s for s in SOURCE_WEIGHTS if source_evidence_count.get(s, 0) == 0]

    source_contributions = {}
    raw_score = 0.0

    for source, weight in SOURCE_WEIGHTS.items():
        if source in sources_present:
            quality = source_max_confidence.get(source, 0.5)
            contribution = weight * quality
            source_contributions[source] = round(contribution, 4)
            raw_score += contribution
        else:
            source_contributions[source] = 0.0

    # Normalize against AVAILABLE sources only
    # Missing telemetry lowers certainty but does NOT destroy confidence
    available_weight = sum(
        SOURCE_WEIGHTS[s] for s in sources_present if s in SOURCE_WEIGHTS
    )
    total_weight = sum(SOURCE_WEIGHTS.values())

    if available_weight <= 0:
        final_score = 0.0
        penalties_applied = {}
        penalty_total = 0.0
    else:
        # Normalize raw score against available weight
        normalized_score = min(1.0, raw_score / available_weight)

        # Scale down by coverage ratio (missing sources reduce certainty)
        coverage_ratio = available_weight / total_weight
        final_score = round(normalized_score * coverage_ratio, 4)

        # Apply small penalty only for missing traces (high-value signal)
        penalties_applied = {}
        penalty_total = 0.0
        if "traces" not in sources_present:
            pen = -0.05  # reduced from -0.15
            penalties_applied["missing_traces"] = pen
            penalty_total += pen

        final_score = max(0.0, min(1.0, round(final_score + penalty_total, 4)))

    logger.info(
        f"[confidence] weighted_score={raw_score:.3f} "
        f"available_weight={available_weight:.3f} "
        f"coverage={available_weight/total_weight:.2f} "
        f"final={final_score:.3f}"
    )

    breakdown = {
        "source_contributions": source_contributions,
        "penalties_applied": penalties_applied,
        "sources_present": sources_present,
        "sources_missing": sources_missing,
        "raw_weighted_score": round(raw_score, 4),
        "penalty_total": round(penalty_total, 4),
        "available_weight": round(available_weight if available_weight > 0 else 0.0, 4),
        "coverage_ratio": round(available_weight / total_weight if available_weight > 0 else 0.0, 4),
    }

    return {
        "weighted_confidence_score": final_score,
        "confidence_breakdown": breakdown,
    }


def _extract_confidence(item: dict) -> float:
    val = item.get("confidence_score", item.get("confidence", 0.5))
    if isinstance(val, str):
        return {"high": 0.9, "medium": 0.6, "low": 0.3}.get(val.lower(), 0.5)
    try:
        return float(val)
    except Exception:
        return 0.5
