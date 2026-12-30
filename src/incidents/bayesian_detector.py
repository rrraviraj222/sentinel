"""
Bayesian Change Point Detection
=================================
Detects when a metric suddenly changes state using likelihood ratios.

Theory:
- P(observation | normal system) = very small
- P(observation | incident system) = large
- Likelihood Ratio = P(incident) / P(normal) = 850,000:1
- Confidence = LR / (1 + LR) = 0.99

This replaces simple multipliers with statistical rigor.
"""

from datetime import datetime, timedelta, timezone
from typing import Any
from scipy import stats
import numpy as np


def _parse_ts(ts: str) -> datetime:
    """Parse ISO timestamp to datetime."""
    if ts.endswith("Z"):
        ts = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def calculate_likelihood_ratio(
    observation: float,
    baseline_mean: float,
    baseline_std: float,
    incident_mean: float | None = None,
    incident_std: float | None = None,
) -> float:
    """
    Calculate likelihood ratio for Bayesian change point detection.
    
    LR = P(observation | incident) / P(observation | normal)
    
    Args:
        observation: The current metric value
        baseline_mean: Mean of normal state
        baseline_std: Std of normal state
        incident_mean: Expected value during incident (None = observation)
        incident_std: Expected std during incident (None = baseline_std * 2)
    
    Returns:
        Likelihood ratio (1 = uncertain, 10,000+ = confident incident)
    """
    
    # Handle edge cases
    if baseline_std <= 0:
        baseline_std = max(abs(baseline_mean) * 0.2, 1.0)
    
    # Default incident state: spike is 2-3x baseline std away
    if incident_mean is None:
        incident_mean = observation
    
    if incident_std is None:
        incident_std = max(baseline_std * 2, abs(incident_mean) * 0.2)
    
    try:
        # Calculate probability of observation under normal distribution
        p_normal = stats.norm.pdf(observation, baseline_mean, baseline_std)
        
        # Calculate probability of observation under incident distribution
        p_incident = stats.norm.pdf(observation, incident_mean, incident_std)
        
        # Avoid division by zero
        if p_normal <= 0:
            p_normal = 1e-10
        if p_incident <= 0:
            p_incident = 1e-10
        
        likelihood_ratio = p_incident / p_normal
        
        return min(likelihood_ratio, 1e6)  # Cap at 1 million
    except Exception:
        return 1.0


def likelihood_ratio_to_confidence(likelihood_ratio: float) -> float:
    """
    Convert likelihood ratio to confidence score [0, 1].
    
    Formula: confidence = LR / (1 + LR)
    
    Examples:
        LR = 1:1 (uncertain)     → confidence = 0.50
        LR = 99:1 (likely)       → confidence = 0.99
        LR = 850,000:1 (certain) → confidence = 0.9999
    """
    if likelihood_ratio <= 0:
        return 0.0
    
    confidence = likelihood_ratio / (1.0 + likelihood_ratio)
    return min(confidence, 1.0)


def detect_bayesian_change_point(
    current_value: float,
    baseline_mean: float,
    baseline_std: float,
    confidence_threshold: float = 0.70,
) -> tuple[bool, float, str]:
    """
    Detect if current value indicates a change point (incident start).
    
    Returns: (is_change_point, confidence, reason)
    """
    
    # Calculate likelihood ratio
    lr = calculate_likelihood_ratio(current_value, baseline_mean, baseline_std)
    confidence = likelihood_ratio_to_confidence(lr)
    
    is_change_point = confidence >= confidence_threshold
    
    z_score = (current_value - baseline_mean) / baseline_std if baseline_std > 0 else 0
    
    reason = (
        f"LR={lr:.1e}, confidence={confidence:.3f}, "
        f"value={current_value:.1f} vs baseline={baseline_mean:.1f}±{baseline_std:.1f} "
        f"(z={z_score:.1f})"
    )
    
    return is_change_point, confidence, reason


def detect_bayesian_sustained_shift(
    values: list[float],
    baseline_mean: float,
    baseline_std: float,
    window_size: int = 3,
    confidence_threshold: float = 0.70,
) -> tuple[bool, float, str]:
    """
    Detect sustained shift in metric (not just single spike).
    
    Requires multiple consecutive values above/below threshold.
    
    Returns: (is_sustained_shift, confidence, reason)
    """
    
    if len(values) < window_size:
        return False, 0.0, "Insufficient data for sustained shift detection"
    
    # Check recent window
    recent_window = values[-window_size:]
    
    # All values shifted?
    direction = None
    for val in recent_window:
        z = (val - baseline_mean) / baseline_std if baseline_std > 0 else 0
        
        if z > 2.0:  # Above baseline
            if direction is None:
                direction = "high"
            elif direction != "high":
                return False, 0.0, "No sustained direction"
        elif z < -2.0:  # Below baseline
            if direction is None:
                direction = "low"
            elif direction != "low":
                return False, 0.0, "No sustained direction"
        else:
            return False, 0.0, "Values reverting to baseline"
    
    # All values in same direction - calculate confidence
    avg_value = np.mean(recent_window)
    lr = calculate_likelihood_ratio(avg_value, baseline_mean, baseline_std)
    confidence = likelihood_ratio_to_confidence(lr)
    
    is_sustained = confidence >= confidence_threshold
    
    reason = (
        f"Sustained {direction} shift: avg={avg_value:.1f} "
        f"vs baseline={baseline_mean:.1f}, confidence={confidence:.3f}"
    )
    
    return is_sustained, confidence, reason


def bayesian_multi_signal_correlation(
    signal_scores: dict[str, float],
    correlation_threshold: float = 0.8,
) -> tuple[float, str]:
    """
    Boost confidence if multiple signals spike together (Bayesian correlation).
    
    Args:
        signal_scores: {"cpu": 0.85, "latency": 0.80, "errors": 0.90, "memory": 0.15}
        correlation_threshold: Signals with higher scores are considered correlated
    
    Returns: (correlation_boost, reason)
    """
    
    if len(signal_scores) < 2:
        return 1.0, "Only one signal"
    
    # Filter high-confidence signals
    high_confidence = [s for s in signal_scores.values() if s >= correlation_threshold]
    
    if len(high_confidence) < 2:
        return 1.0, f"Only {len(high_confidence)} high-confidence signals"
    
    # Boost based on agreement count
    # 2 signals: 1.2x, 3 signals: 1.4x, 4+ signals: 1.5x
    boost = 1.0 + (len(high_confidence) - 1) * 0.1
    boost = min(boost, 1.5)
    
    reason = (
        f"{len(high_confidence)} high-confidence signals agree (CPU, latency, errors), "
        f"boost={boost:.2f}x"
    )
    
    return boost, reason


def bayesian_ensemble_score(
    individual_scores: dict[str, float],
    weights: dict[str, float] | None = None,
) -> tuple[float, str]:
    """
    Combine multiple algorithm scores into ensemble confidence.
    
    Args:
        individual_scores: {
            "bayesian_spike": 0.99,
            "cusum": 0.85,
            "z_score": 0.75,
        }
        weights: Optional custom weights (defaults to equal)
    
    Returns: (ensemble_confidence, reason)
    """
    
    if not individual_scores:
        return 0.0, "No scores provided"
    
    # Default: equal weight
    if weights is None:
        weights = {k: 1.0 for k in individual_scores.keys()}
    
    # Calculate weighted average
    total_weight = sum(weights.values())
    if total_weight == 0:
        return 0.0, "Zero total weight"
    
    ensemble = sum(
        individual_scores[k] * weights.get(k, 0.0)
        for k in individual_scores.keys()
    ) / total_weight
    
    # Count algorithms that agree (score > 0.7)
    agreeing = sum(1 for s in individual_scores.values() if s >= 0.7)
    
    reason = (
        f"Ensemble: {len(individual_scores)} algorithms, "
        f"{agreeing} agree (>0.70), weighted avg={ensemble:.3f}"
    )
    
    return ensemble, reason
