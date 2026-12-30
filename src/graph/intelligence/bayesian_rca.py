"""
Probabilistic Bayesian RCA Engine
==================================
Replaces heuristic causal scoring with Bayesian inference.
Calculates P(root_cause | evidence) using Bayes' theorem.
No external dependencies — pure Python implementation.
"""

import math
from collections import defaultdict


def calculate_bayesian_score(
    evidence: list[dict],
    prior: float = 0.1,
) -> dict:
    """Calculate P(root_cause | evidence) for each service.

    Uses naive Bayes:
    P(RC | E) ∝ P(E | RC) * P(RC)

    Args:
        evidence: list of evidence items with service, confidence, evidence_type
        prior: base probability of any service being root cause
    """
    service_scores = defaultdict(lambda: {"log_likelihood": 0.0, "evidence_count": 0})

    for ev in evidence:
        service = (
            ev.get("service")
            or ev.get("service_name")
            or "unknown"
        )

        # P(evidence | root_cause) based on evidence type and confidence
        likelihood = _evidence_likelihood(ev)

        service_scores[service]["log_likelihood"] += math.log(max(likelihood, 1e-10))
        service_scores[service]["evidence_count"] += 1

    # Convert log-likelihoods to posterior probabilities
    results = {}
    all_log_posteriors = []

    for service, data in service_scores.items():
        log_prior = math.log(max(prior, 1e-10))
        log_posterior = data["log_likelihood"] + log_prior
        all_log_posteriors.append((service, log_posterior, data["evidence_count"]))

    # Normalize using log-sum-exp for numerical stability
    if not all_log_posteriors:
        return {"scores": {}, "most_likely_root_cause": None, "confidence": "none"}

    max_log = max(lp for _, lp, _ in all_log_posteriors)
    log_sum = max_log + math.log(
        sum(math.exp(lp - max_log) for _, lp, _ in all_log_posteriors)
    )

    for service, log_posterior, ev_count in all_log_posteriors:
        normalized = math.exp(log_posterior - log_sum)
        results[service] = {
            "posterior": round(normalized, 4),
            "evidence_count": ev_count,
            "confidence_label": _confidence_label(normalized),
        }

    # Sort by posterior
    sorted_results = dict(
        sorted(results.items(), key=lambda x: x[1]["posterior"], reverse=True)
    )

    top_service = next(iter(sorted_results), None)
    top_score = sorted_results[top_service]["posterior"] if top_service else 0.0

    return {
        "scores": sorted_results,
        "most_likely_root_cause": top_service,
        "top_posterior": round(top_score, 4),
        "confidence": _confidence_label(top_score),
    }


def propagate_failure_probability(
    source_service: str,
    dependency_map: dict,
    initial_probability: float = 0.9,
    decay_factor: float = 0.6,
    max_depth: int = 4,
) -> dict:
    """Propagate failure probability through dependency graph.

    If service A fails with probability P, downstream service B
    fails with probability P * decay_factor * edge_confidence.
    """
    propagated = {}
    queue = [(source_service, initial_probability, 0)]
    visited = set()

    while queue:
        service, prob, depth = queue.pop(0)

        if service in visited or depth > max_depth:
            continue
        visited.add(service)

        propagated[service] = {
            "failure_probability": round(prob, 4),
            "depth": depth,
            "propagation_path": depth > 0,
        }

        # Get downstream dependencies
        targets = dependency_map.get(service, [])
        target_list = targets if isinstance(targets, list) else [targets]

        for target in target_list:
            if isinstance(target, dict):
                target_name = target.get("target", "")
                edge_confidence = target.get("confidence", 0.5)
            else:
                target_name = str(target)
                edge_confidence = 0.5

            if not target_name or target_name in visited:
                continue

            downstream_prob = prob * decay_factor * edge_confidence
            if downstream_prob > 0.01:  # Threshold to stop propagation
                queue.append((target_name, downstream_prob, depth + 1))

    return propagated


def calculate_confidence_interval(
    evidence: list[dict],
    confidence_level: float = 0.95,
) -> dict:
    """Calculate confidence interval for root cause determination.

    Uses Wilson score interval for binomial proportion confidence.
    """
    if not evidence:
        return {"lower": 0.0, "upper": 0.0, "mean": 0.0, "n": 0}

    # Extract confidence scores
    scores = []
    for ev in evidence:
        conf = ev.get("confidence", 0.5)
        if isinstance(conf, str):
            conf = {"high": 0.9, "medium": 0.6, "low": 0.3}.get(conf, 0.5)
        scores.append(float(conf))

    n = len(scores)
    mean = sum(scores) / n

    if n < 2:
        return {"lower": 0.0, "upper": mean, "mean": round(mean, 4), "n": n}

    # Standard error
    variance = sum((s - mean) ** 2 for s in scores) / (n - 1)
    std_error = math.sqrt(variance / n)

    # Z-score for confidence level
    z = 1.96 if confidence_level >= 0.95 else 1.645

    lower = max(0.0, mean - z * std_error)
    upper = min(1.0, mean + z * std_error)

    return {
        "lower": round(lower, 4),
        "upper": round(upper, 4),
        "mean": round(mean, 4),
        "std_error": round(std_error, 4),
        "n": n,
        "confidence_level": confidence_level,
    }


def calculate_joint_probability(
    evidence_items: list[dict],
    dependency_hits: list[dict],
    trace_hits: list[dict],
) -> dict:
    """Calculate joint probability combining multiple evidence sources.

    P(RC) = P(RC|evidence) * P(RC|dependencies) * P(RC|traces)
    """
    # Evidence probability
    ev_prob = _aggregate_probability(evidence_items, "confidence")

    # Dependency probability
    dep_prob = _aggregate_probability(dependency_hits, "confidence")

    # Trace probability
    trace_prob = _aggregate_probability(trace_hits, "confidence")

    # Joint (assuming conditional independence for simplicity)
    # Use geometric mean to avoid over-penalizing missing sources
    probs = [p for p in [ev_prob, dep_prob, trace_prob] if p > 0]

    if not probs:
        joint = 0.0
    else:
        joint = math.exp(sum(math.log(p) for p in probs) / len(probs))

    return {
        "joint_probability": round(joint, 4),
        "evidence_probability": round(ev_prob, 4),
        "dependency_probability": round(dep_prob, 4),
        "trace_probability": round(trace_prob, 4),
        "confidence": _confidence_label(joint),
        "sources_used": len(probs),
    }


# ============================================================
# Internal helpers
# ============================================================


def _evidence_likelihood(ev: dict) -> float:
    """Calculate P(evidence | root_cause) for a single evidence item."""
    base = 0.5

    # Evidence type weight
    ev_type = ev.get("evidence_type", "")
    type_weights = {
        "root_cause": 0.9,
        "symptom": 0.6,
        "observability_gap": 0.3,
        "contributing_factor": 0.4,
    }
    base = type_weights.get(ev_type, base)

    # Confidence adjustment
    conf = ev.get("confidence", 0.5)
    if isinstance(conf, str):
        conf = {"high": 0.9, "medium": 0.6, "low": 0.3}.get(conf, 0.5)

    # Combine
    likelihood = base * float(conf)

    # Boost for strong signals
    signal = str(ev.get("signal", "") or ev.get("message", "")).lower()
    strong_signals = ["oom", "crashloop", "timeout", "connection refused", "deadlock"]
    if any(s in signal for s in strong_signals):
        likelihood = min(likelihood * 1.3, 0.99)

    return max(likelihood, 0.01)


def _confidence_label(score: float) -> str:
    if score >= 0.75:
        return "high"
    elif score >= 0.5:
        return "medium"
    elif score >= 0.25:
        return "low"
    return "very_low"


def _aggregate_probability(items: list[dict], key: str = "confidence") -> float:
    """Aggregate probability from a list of items."""
    if not items:
        return 0.0

    scores = []
    for item in items:
        val = item.get(key, 0.5)
        if isinstance(val, str):
            val = {"high": 0.9, "medium": 0.6, "low": 0.3}.get(val, 0.5)
        scores.append(float(val))

    return sum(scores) / len(scores) if scores else 0.0
