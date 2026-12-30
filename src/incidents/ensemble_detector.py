"""
Ensemble Detector
==================
Combines Bayesian, CUSUM, Z-score, and MAD detectors with voting.

Voting Logic:
- Run all algorithms
- Count votes (algorithm returns score > 0.70)
- Require 2+ algorithms to agree for high confidence
- Return detailed breakdown for debugging

This is production-ready and backward-compatible.
"""

from datetime import datetime, timezone
from typing import Any
import numpy as np

from src.incidents.bayesian_detector import (
    detect_bayesian_change_point,
    likelihood_ratio_to_confidence,
    bayesian_multi_signal_correlation,
)
from src.incidents.cusum_detector import (
    detect_cusum_drift,
    ewma_detector,
    detect_amplification_cascade,
    detect_cusum_spike,
)
from src.incidents.baseline_manager import (
    calculate_z_score,
    calculate_mad_score,
    is_anomaly_simple,
)


def run_ensemble_detection(
    current_value: float,
    baseline: dict,
    historical_values: list[float] | None = None,
    bucket_counts: list[int] | None = None,
    enable_algorithms: set[str] | None = None,
    signal_scores: dict[str, float] | None = None,
) -> dict:
    """
    Run ensemble of anomaly detectors.
    
    Args:
        current_value: Current metric value
        baseline: Baseline dict from baseline_manager
        historical_values: Recent values [v1, v2, v3, ...]
        bucket_counts: Event counts per bucket [1, 2, 3, 5, 15, ...]
        enable_algorithms: Which algorithms to run (None = all)
        signal_scores: Per-signal-type anomaly scores for multi-signal correlation
                       e.g. {"cpu": 0.85, "latency": 0.80, "errors": 0.90}
    
    Returns: {
        "is_anomaly": bool,
        "ensemble_confidence": float [0-1],
        "votes": {"bayesian": 0.99, "cusum": 0.85, ...},
        "algorithms_agreement_count": int,
        "detailed_reasons": {"bayesian": "...", "cusum": "...", ...},
        "recommendation": str,
        "correlation_boost": float,
    }
    """
    
    if enable_algorithms is None:
        enable_algorithms = {
            "bayesian_spike",
            "bayesian_sustained",
            "cusum",
            "cusum_spike",
            "ewma",
            "z_score",
            "mad",
        }
    
    baseline_mean = baseline.get("mean", 50.0)
    baseline_std = baseline.get("std", 10.0)
    
    votes = {}
    reasons = {}
    
    # ===== Algorithm 1: Bayesian Spike Detection =====
    if "bayesian_spike" in enable_algorithms:
        is_spike, confidence, reason = detect_bayesian_change_point(
            current_value, baseline_mean, baseline_std
        )
        votes["bayesian_spike"] = confidence if is_spike else confidence * 0.5
        reasons["bayesian_spike"] = reason
    
    # ===== Algorithm 2: Bayesian Sustained Shift =====
    if "bayesian_sustained" in enable_algorithms and historical_values and len(historical_values) >= 3:
        is_sustained, confidence, reason = detect_bayesian_change_point(
            np.mean(historical_values), baseline_mean, baseline_std
        )
        votes["bayesian_sustained"] = confidence if is_sustained else 0.0
        reasons["bayesian_sustained"] = reason
    
    # ===== Algorithm 3: CUSUM Drift (gradual degradation) =====
    if "cusum" in enable_algorithms and historical_values and len(historical_values) >= 3:
        is_drift, confidence, reason = detect_cusum_drift(
            historical_values, baseline_mean
        )
        if is_drift:
            votes["cusum"] = confidence
        elif len(historical_values) >= 8:
            # Only vote "no" if we have enough data to be sure it's NOT drifting
            # With < 8 points, CUSUM simply can't accumulate enough — abstain instead
            votes["cusum"] = confidence * 0.3
        # else: abstain (don't add to votes dict — algorithm excluded from vote count)
        reasons["cusum"] = reason
    
    # ===== Algorithm 3b: CUSUM Spike (fast-reset, spike-aware) =====
    if "cusum_spike" in enable_algorithms and historical_values and len(historical_values) >= 3:
        is_spike, confidence, reason = detect_cusum_spike(
            historical_values, baseline_mean, baseline_std
        )
        votes["cusum_spike"] = confidence if is_spike else confidence * 0.3
        reasons["cusum_spike"] = reason
    
    # ===== Algorithm 4: EWMA =====
    if "ewma" in enable_algorithms and historical_values and len(historical_values) >= 3:
        is_anomaly, confidence, reason = ewma_detector(historical_values)
        votes["ewma"] = confidence if is_anomaly else 0.0
        reasons["ewma"] = reason
    
    # ===== Algorithm 5: Z-Score =====
    if "z_score" in enable_algorithms:
        z_score = calculate_z_score(current_value, baseline)
        # Z-score > 3 is significant
        confidence = min(1.0, abs(z_score) / 3.0)
        is_anomaly = abs(z_score) > 3.0
        votes["z_score"] = confidence if is_anomaly else 0.0
        reasons["z_score"] = f"Z-score={z_score:.2f}"
    
    # ===== Algorithm 6: MAD (Median Absolute Deviation) =====
    if "mad" in enable_algorithms:
        mad_score = calculate_mad_score(current_value, baseline)
        # MAD > 3.5 is significant
        confidence = min(1.0, abs(mad_score) / 3.5)
        is_anomaly = abs(mad_score) > 3.5
        votes["mad"] = confidence if is_anomaly else 0.0
        reasons["mad"] = f"MAD-score={mad_score:.2f}"
    
    # ===== Algorithm 7: Cascade Detection =====
    if "cascade" in enable_algorithms and bucket_counts and len(bucket_counts) >= 4:
        is_cascade, confidence, reason = detect_amplification_cascade(bucket_counts)
        votes["cascade"] = confidence if is_cascade else 0.0
        reasons["cascade"] = reason
    
    # ===== MULTI-SIGNAL CORRELATION BOOST =====
    correlation_boost = 1.0
    correlation_reason = "No multi-signal data"
    
    if signal_scores and len(signal_scores) >= 2:
        correlation_boost, correlation_reason = bayesian_multi_signal_correlation(
            signal_scores, correlation_threshold=0.70
        )
        reasons["multi_signal_correlation"] = correlation_reason
    
    # ===== VOTING PHASE =====
    
    # Count algorithms voting YES (score > 0.70)
    agreement_votes = sum(1 for s in votes.values() if s >= 0.70)
    total_votes = len(votes)
    
    # Ensemble confidence: weighted average
    if votes:
        ensemble_confidence = float(np.mean(list(votes.values())))
    else:
        ensemble_confidence = 0.0
    
    # Apply multi-signal correlation boost
    ensemble_confidence = min(1.0, ensemble_confidence * correlation_boost)
    
    # Decision logic
    # Require 2+ algorithms to agree for confidence > 0.70
    if agreement_votes >= 2:
        is_anomaly = True
        # Boost confidence if strong agreement
        if agreement_votes >= total_votes * 0.6:  # 60% agree
            ensemble_confidence = min(1.0, ensemble_confidence * 1.1)
    elif agreement_votes == 1 and correlation_boost >= 1.3:
        # Special case: only 1 algorithm fired but multi-signal correlation is strong
        # This catches cases where signals are individually borderline but collectively alarming
        is_anomaly = True
        reasons["override"] = "Single algorithm + strong multi-signal correlation"
    else:
        is_anomaly = False
        ensemble_confidence = ensemble_confidence * 0.5
    
    # Build recommendation
    if is_anomaly and ensemble_confidence >= 0.70:
        recommendation = (
            f"ANOMALY DETECTED (HIGH CONFIDENCE). "
            f"{agreement_votes}/{total_votes} algorithms agree. "
            f"Recommended: Trigger T0 alert."
        )
    elif is_anomaly and ensemble_confidence >= 0.50:
        recommendation = (
            f"Potential anomaly (MEDIUM CONFIDENCE). "
            f"{agreement_votes}/{total_votes} algorithms agree. "
            f"Recommended: Monitor or trigger with lower threshold."
        )
    elif is_anomaly:
        recommendation = (
            f"Weak anomaly signal (LOW CONFIDENCE). "
            f"{agreement_votes}/{total_votes} algorithms agree. "
            f"Recommended: Require additional evidence."
        )
    else:
        recommendation = (
            f"No anomaly detected (NORMAL). "
            f"{agreement_votes}/{total_votes} algorithms triggered. "
            f"Recommended: Continue monitoring."
        )
    
    return {
        "is_anomaly": is_anomaly,
        "ensemble_confidence": round(ensemble_confidence, 3),
        "votes": {k: round(v, 3) for k, v in votes.items()},
        "algorithms_agreement_count": agreement_votes,
        "total_algorithms": total_votes,
        "agreement_percentage": round(100 * agreement_votes / total_votes, 1) if total_votes > 0 else 0,
        "detailed_reasons": reasons,
        "recommendation": recommendation,
        "baseline_source": baseline.get("source", "unknown"),
        "correlation_boost": round(correlation_boost, 3),
    }


def voting_majority(votes: dict[str, float], threshold: float = 0.70) -> tuple[bool, float]:
    """
    Simple majority voting: do 50%+ of algorithms agree?
    
    Returns: (is_anomaly, confidence)
    """
    if not votes:
        return False, 0.0
    
    agreeing = sum(1 for v in votes.values() if v >= threshold)
    total = len(votes)
    
    is_anomaly = agreeing >= total / 2
    confidence = float(np.mean(list(votes.values())))
    
    return is_anomaly, confidence


def voting_unanimous(votes: dict[str, float], threshold: float = 0.70) -> tuple[bool, float]:
    """
    Unanimous voting: do ALL algorithms agree?
    
    Most conservative, lowest false positive rate.
    
    Returns: (is_anomaly, confidence)
    """
    if not votes:
        return False, 0.0
    
    agreeing = sum(1 for v in votes.values() if v >= threshold)
    total = len(votes)
    
    is_anomaly = agreeing == total
    confidence = float(np.min(list(votes.values()))) if votes else 0.0
    
    return is_anomaly, confidence


def voting_super_majority(votes: dict[str, float], threshold: float = 0.70) -> tuple[bool, float]:
    """
    Super-majority voting: do 75%+ of algorithms agree?
    
    Good balance between false positives and false negatives.
    
    Returns: (is_anomaly, confidence)
    """
    if not votes:
        return False, 0.0
    
    agreeing = sum(1 for v in votes.values() if v >= threshold)
    total = len(votes)
    
    is_anomaly = agreeing >= total * 0.75
    confidence = float(np.mean(list(votes.values())))
    
    return is_anomaly, confidence


def get_algorithm_recommendation_reason(
    ensemble_result: dict,
    max_reasons: int = 3,
) -> str:
    """
    Extract top reasons from detailed_reasons dict.
    
    Returns human-readable explanation.
    """
    
    # Get top voting algorithms
    votes = ensemble_result.get("votes", {})
    top_3 = sorted(votes.items(), key=lambda x: x[1], reverse=True)[:max_reasons]
    
    lines = []
    for algo_name, score in top_3:
        reason = ensemble_result.get("detailed_reasons", {}).get(algo_name, "")
        if reason:
            # Truncate long reasons
            reason = reason[:100] + "..." if len(reason) > 100 else reason
            lines.append(f"- {algo_name}: {score:.3f} ({reason})")
    
    return "\n".join(lines)
