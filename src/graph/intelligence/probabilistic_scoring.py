"""
Weighted Probabilistic Causal Scoring
=======================================
Replaces static heuristic confidence with explainable weighted scoring.
No black-box ML — every score component is traceable.

Scoring dimensions:
1. Temporal proximity (closer to incident = higher weight)
2. Trace correlation (in the actual failing request path)
3. Dependency propagation (upstream of failing services)
4. Historical similarity (seen this pattern before)
5. Error severity (critical signals > info signals)
6. Latency amplification (slow services propagate failure)
7. Deployment proximity (recent deploy near failure time)
8. Blast radius size (wider impact = more likely root cause)
9. Retry amplification (retries indicate upstream pressure)

Penalties:
- Conflicting evidence
- Stale evidence (old timestamps)
- Missing evidence (gaps in data)
"""

from collections import defaultdict
from datetime import datetime, timezone

from src.common.logger import get_logger

logger = get_logger()

# Weight configuration (tunable)
WEIGHTS = {
    "temporal_proximity": 0.15,
    "trace_correlation": 0.20,
    "dependency_propagation": 0.15,
    "historical_similarity": 0.10,
    "error_severity": 0.15,
    "latency_amplification": 0.10,
    "deployment_proximity": 0.08,
    "blast_radius": 0.05,
    "retry_amplification": 0.02,
}

PENALTIES = {
    "conflicting_evidence": -0.15,
    "stale_evidence": -0.10,
    "missing_evidence": -0.05,
}


def calculate_probabilistic_scores(state: dict) -> dict:
    """Calculate weighted probabilistic scores for all evidence.

    Args:
        state: full investigation state

    Returns:
        {
            "probabilistic_scores": [...],
            "root_cause_confidence": {...},
            "uncertainty_score": float,
            "evidence_weights": {...},
            "propagation_scores": {...},
        }
    """
    # Extract inputs — prefer causal_evidence (already heuristic-scored) over ranked_evidence
    evidence = state.get("causal_evidence") or state.get("ranked_evidence") or []
    if not evidence:
        # Fallback: check normalized_evidence with failure_role set
        evidence = [e for e in (state.get("normalized_evidence") or []) if isinstance(e, dict) and e.get("failure_role")]
    # Guard: drop any non-dict items that would crash .get() calls downstream
    evidence = [e for e in evidence if isinstance(e, dict)]
    dep_graph = state.get("runtime_dependency_graph", {}) or {}
    trace_edges = [e for e in (state.get("runtime_trace_edges", []) or []) if isinstance(e, dict)]
    timeline = [e for e in ((state.get("incident_timeline", []) or state.get("timeline", [])) or []) if isinstance(e, dict)]
    historical = [e for e in (state.get("historical_matches", []) or []) if isinstance(e, dict)]
    blast = state.get("blast_radius", {}) or {}
    failure_prop = [e for e in (state.get("failure_propagation", []) or []) if isinstance(e, dict)]
    first_failure = state.get("first_failure_event", {}) or {}

    if not evidence:
        return _empty_result()

    # Build lookup structures
    trace_services = _extract_trace_services(trace_edges)
    dep_lookup = _build_dep_lookup(dep_graph)
    timeline_timestamps = _extract_timeline_timestamps(timeline)
    deploy_time = _find_deployment_time(timeline)
    incident_time = _find_incident_time(first_failure, timeline)

    # Score each evidence item
    scored = []
    service_scores = defaultdict(list)

    for ev in evidence:
        item = dict(ev)
        service = _get_service(item)

        # Calculate each dimension
        dimensions = {}

        dimensions["temporal_proximity"] = _score_temporal_proximity(
            item, incident_time
        )
        dimensions["trace_correlation"] = _score_trace_correlation(
            service, trace_services, trace_edges
        )
        dimensions["dependency_propagation"] = _score_dependency_propagation(
            service, dep_lookup, failure_prop
        )
        dimensions["historical_similarity"] = _score_historical_similarity(
            service, item, historical
        )
        dimensions["error_severity"] = _score_error_severity(item)
        dimensions["latency_amplification"] = _score_latency_amplification(
            service, trace_edges
        )
        dimensions["deployment_proximity"] = _score_deployment_proximity(
            item, deploy_time
        )
        dimensions["blast_radius"] = _score_blast_radius(service, blast)
        dimensions["retry_amplification"] = _score_retry_amplification(item)

        # Calculate weighted score
        raw_score = sum(
            dimensions[dim] * WEIGHTS[dim]
            for dim in WEIGHTS
        )

        # Apply penalties
        penalties = _calculate_penalties(item, evidence, incident_time)
        penalty_total = sum(penalties.values())

        final_score = max(0.0, min(1.0, raw_score + penalty_total))

        item["probabilistic_score"] = round(final_score, 4)
        item["score_dimensions"] = {k: round(v, 3) for k, v in dimensions.items()}
        item["penalties"] = {k: round(v, 3) for k, v in penalties.items() if v != 0}
        item["raw_score"] = round(raw_score, 4)

        scored.append(item)
        service_scores[service].append(final_score)

    # Sort by probabilistic score
    scored.sort(key=lambda x: x.get("probabilistic_score", 0), reverse=True)

    # Calculate root cause confidence
    root_cause_confidence = _calculate_root_cause_confidence(scored, service_scores)

    # Calculate uncertainty
    uncertainty = _calculate_uncertainty(scored, evidence)

    # Calculate propagation scores per service
    propagation_scores = _calculate_propagation_scores(service_scores, dep_lookup)

    # Evidence weights summary
    evidence_weights = {
        "dimensions": WEIGHTS,
        "total_evidence": len(scored),
        "high_confidence_count": sum(1 for s in scored if s["probabilistic_score"] >= 0.7),
        "low_confidence_count": sum(1 for s in scored if s["probabilistic_score"] < 0.3),
    }

    logger.info(
        f"Probabilistic scoring: {len(scored)} items, "
        f"top={scored[0]['probabilistic_score'] if scored else 0}, "
        f"uncertainty={uncertainty:.3f}, "
        f"root_cause={root_cause_confidence.get('service', 'unknown')}"
    )

    return {
        "probabilistic_scores": scored,
        "root_cause_confidence": root_cause_confidence,
        "uncertainty_score": round(uncertainty, 4),
        "evidence_weights": evidence_weights,
        "propagation_scores": propagation_scores,
    }


# ============================================================
# Scoring Dimensions
# ============================================================


def _score_temporal_proximity(item: dict, incident_time: datetime | None) -> float:
    """Score based on how close the event is to the incident start.
    Closer = higher score."""
    if not incident_time:
        return 0.5  # Neutral if no incident time

    ts = _parse_timestamp(item.get("timestamp", ""))
    if not ts:
        return 0.3

    delta = abs((ts - incident_time).total_seconds())

    # Within 1 minute = 1.0, within 5 min = 0.7, within 30 min = 0.4
    if delta <= 60:
        return 1.0
    elif delta <= 300:
        return 0.7
    elif delta <= 1800:
        return 0.4
    else:
        return 0.1


def _score_trace_correlation(
    service: str, trace_services: set, trace_edges: list[dict]
) -> float:
    """Score based on whether service appears in the failing trace path."""
    if not trace_services:
        return 0.3  # No trace data — neutral

    if service in trace_services:
        # Check if it's on an error edge
        for edge in trace_edges:
            if not isinstance(edge, dict):
                continue
            if edge.get("has_errors") and (
                edge.get("source") == service or edge.get("target") == service
            ):
                return 1.0
        return 0.7  # In trace but no error on its edge

    return 0.1  # Not in trace at all


def _score_dependency_propagation(
    service: str, dep_lookup: dict, failure_prop: list[dict]
) -> float:
    """Score based on dependency position relative to failures.
    Upstream of failures = higher score (likely cause)."""
    if not dep_lookup:
        return 0.3

    # Check if service is upstream of any failed service
    failed_services = {f.get("service", "") for f in failure_prop}

    downstreams = dep_lookup.get(service, set())
    upstream_of_failure = downstreams & failed_services

    if upstream_of_failure:
        return 1.0  # Directly upstream of a failed service

    # Check if any failed service is upstream of this one (this is a symptom)
    for failed_svc in failed_services:
        if service in dep_lookup.get(failed_svc, set()):
            return 0.3  # Downstream of failure = symptom, not cause

    if downstreams:
        return 0.5  # Has downstreams but none failed

    return 0.2


def _score_historical_similarity(
    service: str, item: dict, historical: list[dict]
) -> float:
    """Score based on similarity to past incidents."""
    if not historical:
        return 0.3  # No history — neutral

    max_similarity = 0.0
    for match in historical:
        if not isinstance(match, dict):
            continue
        record = match.get("record") or match.get("pattern", match)
        if not isinstance(record, dict):
            continue
        similarity = match.get("similarity_score", 0)

        if record.get("service", "").lower() == service.lower():
            max_similarity = max(max_similarity, similarity)

    if max_similarity >= 0.7:
        return 1.0
    elif max_similarity >= 0.4:
        return 0.6
    elif max_similarity > 0:
        return 0.4

    return 0.2


def _score_error_severity(item: dict) -> float:
    """Score based on error severity/type."""
    # Support both evidence_type (lowercase) and failure_role (uppercase) field names
    evidence_type = (
        item.get("evidence_type")
        or (item.get("failure_role") or "").lower().replace("_", "_")
        or item.get("evidence_role")
        or ""
    )
    # Normalize: ROOT_CAUSE -> root_cause, SYMPTOM -> symptom
    evidence_type = evidence_type.lower()
    confidence = item.get("confidence", "low")

    # Evidence type weight
    type_scores = {
        "root_cause": 1.0,
        "symptom": 0.5,
        "contributing_factor": 0.4,
        "observability_gap": 0.2,
        "propagation": 0.6,
        "noise": 0.05,
    }
    type_score = type_scores.get(evidence_type, 0.3)

    # Confidence weight
    conf_scores = {"high": 1.0, "medium": 0.6, "low": 0.3}
    if isinstance(confidence, str):
        conf_score = conf_scores.get(confidence.lower(), 0.3)
    else:
        conf_score = float(confidence)

    return (type_score + conf_score) / 2


def _score_latency_amplification(service: str, trace_edges: list[dict]) -> float:
    """Score based on latency — slow services propagate failure."""
    max_latency = 0.0

    for edge in trace_edges:
        if not isinstance(edge, dict):
            continue
        if edge.get("source") == service or edge.get("target") == service:
            latency = edge.get("latency_ms", 0)
            max_latency = max(max_latency, latency)

    if max_latency >= 5000:
        return 1.0
    elif max_latency >= 2000:
        return 0.7
    elif max_latency >= 1000:
        return 0.5
    elif max_latency > 0:
        return 0.3

    return 0.1  # No latency data


def _score_deployment_proximity(item: dict, deploy_time: datetime | None) -> float:
    """Score based on proximity to a deployment event."""
    if not deploy_time:
        return 0.3

    ts = _parse_timestamp(item.get("timestamp", ""))
    if not ts:
        return 0.3

    # How close is this event to the deployment?
    delta = (ts - deploy_time).total_seconds()

    # Event happened after deployment and within 10 minutes = high correlation
    if 0 <= delta <= 600:
        return 1.0
    elif 0 <= delta <= 1800:
        return 0.6
    elif -300 <= delta < 0:
        return 0.4  # Slightly before deploy (pre-existing)

    return 0.1


def _score_blast_radius(service: str, blast: dict) -> float:
    """Score based on blast radius — wider impact = more likely root cause."""
    if not blast or not isinstance(blast, dict):
        return 0.3

    source_service = blast.get("source_service", "")
    severity = blast.get("severity", "low")

    if service == source_service:
        # This IS the blast source
        severity_scores = {"critical": 1.0, "high": 0.8, "medium": 0.6, "low": 0.4}
        return severity_scores.get(severity, 0.4)

    # Check if service is in impacted list
    impacted = blast.get("impacted_services", {})
    if isinstance(impacted, dict) and service in impacted:
        return 0.3  # Impacted = symptom, not cause

    return 0.2


def _score_retry_amplification(item: dict) -> float:
    """Score based on retry signals — retries indicate upstream pressure."""
    signal = str(item.get("signal", "") or item.get("message", "") or item.get("issue", "")).lower()

    retry_keywords = ["retry", "retries", "backoff", "back-off", "attempt"]
    if any(kw in signal for kw in retry_keywords):
        return 0.8

    return 0.3


# ============================================================
# Penalties
# ============================================================


def _calculate_penalties(
    item: dict, all_evidence: list[dict], incident_time: datetime | None
) -> dict:
    """Calculate penalty scores for an evidence item."""
    penalties = {}

    # Conflicting evidence penalty
    service = _get_service(item)
    item_type = item.get("evidence_type", "")

    conflicting = 0
    for other in all_evidence:
        if other is item:
            continue
        other_service = _get_service(other)
        if other_service == service and other.get("evidence_type") != item_type:
            # Same service, different classification = conflict
            conflicting += 1

    if conflicting >= 2:
        penalties["conflicting_evidence"] = PENALTIES["conflicting_evidence"]

    # Stale evidence penalty
    ts = _parse_timestamp(item.get("timestamp", ""))
    if ts and incident_time:
        age_hours = abs((ts - incident_time).total_seconds()) / 3600
        if age_hours > 24:
            penalties["stale_evidence"] = PENALTIES["stale_evidence"]

    # Missing evidence penalty (no timestamp, no signal)
    if not item.get("timestamp") and not item.get("signal") and not item.get("issue"):
        penalties["missing_evidence"] = PENALTIES["missing_evidence"]

    return penalties


# ============================================================
# Aggregate Calculations
# ============================================================


def _calculate_root_cause_confidence(
    scored: list[dict], service_scores: dict
) -> dict:
    """Determine the most likely root cause service and confidence.
    Prefers upstream services when evidence supports it."""
    if not scored:
        return {"service": "unknown", "confidence": 0.0, "label": "none"}

    # Aggregate scores by service
    service_avg = {}
    for svc, scores in service_scores.items():
        if scores and svc and svc != "unknown":
            service_avg[svc] = sum(scores) / len(scores)

    if not service_avg:
        return {"service": "unknown", "confidence": 0.0, "label": "none"}

    sorted_services = sorted(service_avg.items(), key=lambda x: x[1], reverse=True)
    top_service, top_score = sorted_services[0]

    # Upstream preference: if top service has a downstream_of_failure score boost,
    # check if any upstream candidate scores within 0.1 of top
    upstream_candidate = _find_upstream_candidate(scored, service_avg, top_service)
    if upstream_candidate and upstream_candidate != top_service:
        upstream_score = service_avg[upstream_candidate]
        if upstream_score >= top_score - 0.10:
            logger.info(
                f"[causal_chain] root_candidate={upstream_candidate} "
                f"reason=upstream_preference over {top_service} "
                f"(score={upstream_score:.3f} vs {top_score:.3f})"
            )
            top_service = upstream_candidate
            top_score = upstream_score
            # Re-sort with new top
            sorted_services = sorted(service_avg.items(), key=lambda x: x[1], reverse=True)

    logger.info(
        f"[causal_chain] root_candidate={top_service} "
        f"reason=highest_causal_score score={top_score:.3f}"
    )

    separation = 0.0
    if len(sorted_services) >= 2:
        second_score = sorted_services[1][1] if sorted_services[0][0] == top_service else sorted_services[0][1]
        separation = abs(top_score - second_score)

    if top_score >= 0.7 and separation >= 0.15:
        label = "high"
    elif top_score >= 0.5:
        label = "medium"
    elif top_score >= 0.3:
        label = "low"
    else:
        label = "low"  # still return the best candidate, never "none" if we have evidence

    return {
        "service": top_service,
        "confidence": round(top_score, 4),
        "label": label,
        "separation_from_second": round(separation, 4),
        "all_candidates": [
            {"service": svc, "score": round(score, 4)}
            for svc, score in sorted_services[:5]
        ],
    }


def _find_upstream_candidate(
    scored: list[dict], service_avg: dict, current_top: str
) -> str | None:
    """Return a service that appears to be upstream of the current top candidate.
    Looks for evidence items with dependency_propagation score = 1.0 (upstream of failure)."""
    upstream_scores: dict[str, float] = {}
    for item in scored:
        svc = _get_service(item)
        if svc == current_top or svc == "unknown":
            continue
        dims = item.get("score_dimensions", {})
        if dims.get("dependency_propagation", 0) >= 0.9:
            upstream_scores[svc] = max(
                upstream_scores.get(svc, 0.0),
                item.get("probabilistic_score", 0.0),
            )
    if not upstream_scores:
        return None
    return max(upstream_scores, key=upstream_scores.get)


def _calculate_uncertainty(scored: list[dict], raw_evidence: list[dict]) -> float:
    """Calculate overall uncertainty score.

    High uncertainty when:
    - Scores are clustered (no clear winner)
    - Many penalties applied
    - Low evidence count
    - Missing data sources
    """
    if not scored:
        return 1.0

    scores = [s.get("probabilistic_score", 0) for s in scored]

    # Score spread (low spread = high uncertainty)
    if len(scores) >= 2:
        spread = max(scores) - min(scores)
    else:
        spread = 0.0

    # Penalty count
    total_penalties = sum(
        len(s.get("penalties", {})) for s in scored
    )
    penalty_ratio = total_penalties / max(len(scored), 1)

    # Evidence count factor
    count_factor = min(len(scored) / 5, 1.0)  # More evidence = less uncertainty

    # Source diversity
    sources = set()
    for ev in raw_evidence:
        sources.add(ev.get("source", ""))
    source_factor = min(len(sources) / 3, 1.0)

    # Uncertainty = inverse of confidence signals
    uncertainty = 1.0 - (
        spread * 0.3
        + count_factor * 0.3
        + source_factor * 0.2
        + (1.0 - penalty_ratio) * 0.2
    )

    return max(0.0, min(1.0, uncertainty))


def _calculate_propagation_scores(
    service_scores: dict, dep_lookup: dict
) -> dict:
    """Calculate failure propagation probability per service."""
    propagation = {}

    for service, scores in service_scores.items():
        avg_score = sum(scores) / len(scores) if scores else 0
        downstreams = dep_lookup.get(service, set())

        # Propagation = how likely this service's failure spreads
        prop_score = avg_score * min(len(downstreams) / 3, 1.0)

        propagation[service] = {
            "propagation_probability": round(prop_score, 4),
            "downstream_count": len(downstreams),
            "evidence_score": round(avg_score, 4),
        }

    return dict(sorted(
        propagation.items(),
        key=lambda x: x[1]["propagation_probability"],
        reverse=True,
    ))


# ============================================================
# Helpers
# ============================================================


def _get_service(item: dict) -> str:
    svc = (
        item.get("service")
        or item.get("service_name")
        or item.get("target_service")
        or item.get("source_service")
        or item.get("component")
        or ""
    )
    return svc if svc and svc != "unknown" else ""


def _extract_trace_services(trace_edges: list[dict]) -> set:
    services = set()
    for edge in trace_edges:
        services.add(edge.get("source", ""))
        services.add(edge.get("target", ""))
    services.discard("")
    return services


def _build_dep_lookup(dep_graph: dict) -> dict:
    """Build service -> set of downstream services."""
    lookup = defaultdict(set)
    for service, data in dep_graph.items():
        if isinstance(data, dict):
            downstreams = data.get("downstreams", {})
            if isinstance(downstreams, dict):
                lookup[service] = set(downstreams.keys())
            elif isinstance(downstreams, list):
                lookup[service] = {d.get("target", "") for d in downstreams if isinstance(d, dict)}
        elif isinstance(data, list):
            for d in data:
                target = d.get("target", "") if isinstance(d, dict) else str(d)
                if target:
                    lookup[service].add(target)
    return dict(lookup)


def _extract_timeline_timestamps(timeline: list[dict]) -> list[datetime]:
    timestamps = []
    for ev in timeline:
        ts = _parse_timestamp(ev.get("timestamp", ""))
        if ts:
            timestamps.append(ts)
    return sorted(timestamps)


def _find_deployment_time(timeline: list[dict]) -> datetime | None:
    for ev in timeline:
        event_text = str(ev.get("event", "") or ev.get("message", "")).lower()
        if "deploy" in event_text:
            return _parse_timestamp(ev.get("timestamp", ""))
    return None


def _find_incident_time(first_failure: dict, timeline: list[dict]) -> datetime | None:
    # Use first failure timestamp
    if first_failure:
        ts = _parse_timestamp(first_failure.get("timestamp", ""))
        if ts:
            return ts

    # Fallback: first high/critical event in timeline
    for ev in timeline:
        if ev.get("severity") in ("high", "critical"):
            ts = _parse_timestamp(ev.get("timestamp", ""))
            if ts:
                return ts

    return None


def _parse_timestamp(value: str) -> datetime | None:
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    except Exception:
        return None


def _empty_result() -> dict:
    return {
        "probabilistic_scores": [],
        "root_cause_confidence": {"service": "unknown", "confidence": 0.0, "label": "none"},
        "uncertainty_score": 1.0,
        "evidence_weights": {},
        "propagation_scores": {},
    }
