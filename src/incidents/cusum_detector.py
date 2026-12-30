"""
CUSUM - Cumulative Sum Control Chart
======================================
Detects sustained shifts in metrics (not just spikes).

Perfect for catching:
- Gradual memory leaks
- Slowly increasing latency
- Connection pool exhaustion
- Accumulating backlog

Theory:
- CUSUM = cumulative sum of deviations from baseline
- When CUSUM > threshold, a sustained problem is detected
- CUSUM resets if metric returns to baseline (no false positives on transients)
"""

from typing import Any
import numpy as np


def calculate_cusum(
    values: list[float],
    baseline_mean: float,
    threshold: float | None = None,
    slack: float = 0.5,
) -> tuple[float, bool, str]:
    """
    Calculate CUSUM for drift detection.
    
    CUSUM = max(0, CUSUM_prev + (value - baseline - slack))
    
    When CUSUM exceeds threshold, a sustained shift is detected.
    
    Args:
        values: List of metric values
        baseline_mean: Expected normal value
        threshold: Detection threshold (None = auto-calculate from std)
        slack: Allowance for normal variation (units = baseline_std)
    
    Returns: (cusum_value, anomaly_detected, reason)
    """
    
    if len(values) < 2:
        return 0.0, False, "Insufficient data"
    
    # Calculate baseline std from first part of series
    baseline_window = values[:max(2, len(values) // 3)]
    baseline_std = float(np.std(baseline_window)) if len(baseline_window) > 1 else 1.0
    
    if baseline_std <= 0:
        baseline_std = max(abs(baseline_mean) * 0.1, 1.0)
    
    # Auto-calculate threshold if not provided
    if threshold is None:
        threshold = 5 * baseline_std  # 5-sigma threshold
    
    # Calculate CUSUM
    cusum = 0.0
    max_cusum = 0.0
    cusum_history = []
    
    for value in values:
        deviation = value - baseline_mean - slack
        cusum = max(0.0, cusum + deviation)
        cusum_history.append(cusum)
        max_cusum = max(max_cusum, cusum)
    
    # Current CUSUM
    current_cusum = cusum_history[-1] if cusum_history else 0.0
    
    # Is anomaly?
    anomaly = current_cusum > threshold
    
    # Normalized score [0, 1]
    if threshold > 0:
        score = min(1.0, current_cusum / threshold)
    else:
        score = 0.0
    
    reason = (
        f"CUSUM={current_cusum:.1f}, threshold={threshold:.1f}, "
        f"deviation_avg={(np.mean([v - baseline_mean for v in values])):.1f}, "
        f"anomaly={anomaly}"
    )
    
    return current_cusum, anomaly, reason


def cusum_to_confidence(
    cusum_value: float,
    threshold: float,
    max_value: float = 1000.0,
) -> float:
    """
    Convert CUSUM value to confidence score [0, 1].
    
    Args:
        cusum_value: Current CUSUM
        threshold: CUSUM threshold for detection
        max_value: Maximum CUSUM value before clipping
    
    Returns: Confidence [0, 1]
    """
    
    if cusum_value <= 0:
        return 0.0
    
    if cusum_value < threshold:
        # Below threshold: scale [0, 0.5]
        return 0.5 * (cusum_value / threshold)
    
    # Above threshold: scale [0.5, 1.0]
    above_threshold = cusum_value - threshold
    return 0.5 + 0.5 * min(1.0, above_threshold / (max_value - threshold))


def detect_cusum_drift(
    values: list[float],
    baseline_mean: float,
    confidence_threshold: float = 0.70,
) -> tuple[bool, float, str]:
    """
    Detect sustained drift using CUSUM.
    
    Returns: (is_drift, confidence, reason)
    """
    
    if len(values) < 3:
        return False, 0.0, "Insufficient data for CUSUM"
    
    cusum, anomaly, reason = calculate_cusum(values, baseline_mean)
    
    # Calculate baseline std for threshold calculation
    baseline_std = float(np.std(values[:max(2, len(values) // 3)]))
    if baseline_std <= 0:
        baseline_std = max(abs(baseline_mean) * 0.1, 1.0)
    
    threshold = 5 * baseline_std
    confidence = cusum_to_confidence(cusum, threshold)
    
    is_drift = confidence >= confidence_threshold
    
    detailed_reason = f"{reason} | confidence={confidence:.3f}"
    
    return is_drift, confidence, detailed_reason


def ewma_detector(
    values: list[float],
    alpha: float = 0.3,
    threshold_std_multiplier: float = 3.0,
) -> tuple[bool, float, str]:
    """
    Exponential Weighted Moving Average for trend detection.
    
    EWMA = α * current + (1 - α) * EWMA_prev
    
    Good for detecting when current reading diverges from trend.
    
    Args:
        values: List of metric values
        alpha: Smoothing factor [0.1 to 0.5]. Higher = more weight on current.
        threshold_std_multiplier: How many stds away = anomaly
    
    Returns: (is_anomaly, confidence, reason)
    """
    
    if len(values) < 2:
        return False, 0.0, "Insufficient data for EWMA"
    
    # Calculate baseline (first half of values)
    baseline_part = values[:max(2, len(values) // 2)]
    baseline_mean = float(np.mean(baseline_part))
    baseline_std = float(np.std(baseline_part))
    
    if baseline_std <= 0:
        baseline_std = max(abs(baseline_mean) * 0.1, 1.0)
    
    # Calculate EWMA
    ewma = baseline_mean
    ewma_history = []
    
    for value in values:
        ewma = alpha * value + (1 - alpha) * ewma
        ewma_history.append(ewma)
    
    # Current value vs EWMA trend
    current_value = values[-1]
    current_ewma = ewma_history[-1]
    deviation = abs(current_value - current_ewma)
    
    # Z-score of deviation
    z_score = deviation / baseline_std if baseline_std > 0 else 0
    
    threshold = threshold_std_multiplier
    is_anomaly = z_score > threshold
    
    # Confidence
    confidence = min(1.0, z_score / threshold)
    
    reason = (
        f"EWMA={current_ewma:.1f}, current={current_value:.1f}, "
        f"deviation={deviation:.1f}, z-score={z_score:.1f}, anomaly={is_anomaly}"
    )
    
    return is_anomaly, confidence, reason


def detect_cusum_spike(
    values: list[float],
    baseline_mean: float,
    baseline_std: float | None = None,
    sensitivity: float = 2.0,
) -> tuple[bool, float, str]:
    """
    CUSUM variant optimized for spike detection (not just drift).

    Unlike standard CUSUM which accumulates slowly, this uses a shorter
    memory and higher sensitivity to catch sudden jumps.

    Logic:
    - Uses a fast-reset CUSUM: resets to half when below threshold
    - Combines upward CUSUM with rate-of-change detection
    - A single large jump can trigger if deviation > sensitivity * std

    Args:
        values: Recent metric values (at least 3)
        baseline_mean: Expected normal value
        baseline_std: Baseline standard deviation (auto-calculated if None)
        sensitivity: How many stds above baseline to flag (default 2.0)

    Returns: (is_spike, confidence, reason)
    """
    if len(values) < 3:
        return False, 0.0, "Insufficient data for CUSUM spike"

    if baseline_std is None:
        # Estimate from the earlier portion of values
        baseline_window = values[:max(2, len(values) // 2)]
        baseline_std = float(np.std(baseline_window)) if len(baseline_window) > 1 else 1.0
    if baseline_std <= 0:
        baseline_std = max(abs(baseline_mean) * 0.1, 1.0)

    # Fast-reset CUSUM — resets to half when value returns toward baseline
    cusum = 0.0
    slack = baseline_std * 0.5  # Tighter slack than standard CUSUM
    max_cusum = 0.0

    for value in values:
        deviation = value - baseline_mean - slack
        cusum = max(0.0, cusum + deviation)
        max_cusum = max(max_cusum, cusum)
        # Fast reset: if value is near baseline, decay cusum
        if value <= baseline_mean + baseline_std:
            cusum *= 0.5

    # Rate-of-change: last value vs second-to-last
    rate_of_change = (values[-1] - values[-2]) / baseline_std if baseline_std > 0 else 0

    # Spike threshold: lower than standard CUSUM (3 * std instead of 5 * std)
    spike_threshold = sensitivity * baseline_std * len(values)

    # Combined score: CUSUM accumulation + instantaneous jump
    cusum_score = min(1.0, max_cusum / spike_threshold) if spike_threshold > 0 else 0.0
    jump_score = min(1.0, abs(rate_of_change) / (sensitivity * 2))

    # Weighted: 60% CUSUM, 40% rate-of-change
    combined_score = 0.6 * cusum_score + 0.4 * jump_score

    is_spike = combined_score >= 0.70
    confidence = combined_score

    reason = (
        f"CUSUM-spike: cusum={max_cusum:.1f}, threshold={spike_threshold:.1f}, "
        f"rate_of_change={rate_of_change:.1f}σ, combined_score={combined_score:.3f}"
    )

    return is_spike, confidence, reason


def detect_change_point(values: list[float], threshold: float = 5.0) -> int | None:
    """
    Run CUSUM on a list of values. Returns the index of the first change-point,
    or None if no significant change detected.

    threshold: sensitivity — lower = more sensitive (detects smaller shifts)
    """
    if len(values) < 5:
        return None

    mean = sum(values) / len(values)
    s_pos = 0.0
    s_neg = 0.0

    for i, val in enumerate(values):
        s_pos = max(0, s_pos + (val - mean) - threshold)
        s_neg = max(0, s_neg - (val - mean) - threshold)

        if s_pos > threshold * 4 or s_neg > threshold * 4:
            return i

    return None


def detect_amplification_cascade(
    bucket_counts: list[int],
    baseline_mean: float | None = None,
) -> tuple[bool, float, str]:
    """
    Detect amplification cascade - events increasing exponentially.
    
    Pattern: [1, 2, 4, 8, 16, 32, ...] indicates retry loop or cascade.
    
    Args:
        bucket_counts: Event counts per time bucket
        baseline_mean: Expected count per bucket (None = auto)
    
    Returns: (is_cascade, confidence, reason)
    """
    
    if len(bucket_counts) < 4:
        return False, 0.0, "Insufficient buckets for cascade detection"
    
    # Get recent window (last 5 buckets)
    recent = bucket_counts[-5:]
    
    # Check for geometric growth
    growth_ratios = []
    for i in range(1, len(recent)):
        if recent[i-1] > 0:
            ratio = recent[i] / recent[i-1]
            growth_ratios.append(ratio)
    
    if not growth_ratios:
        return False, 0.0, "No growth detected"
    
    avg_growth = np.mean(growth_ratios)
    
    # Exponential amplification: growth > 1.5x per bucket
    is_cascade = avg_growth > 1.5
    
    # Confidence based on consistency of growth
    std_growth = float(np.std(growth_ratios)) if len(growth_ratios) > 1 else 0
    
    # High confidence if growth is consistent (low std)
    confidence = min(1.0, 1.0 - (std_growth / 2.0)) if avg_growth > 1.2 else 0.0
    
    reason = (
        f"Cascade pattern: avg_growth={avg_growth:.2f}x per bucket, "
        f"growth_consistency={1.0 - std_growth:.2f}, counts={recent}"
    )
    
    return is_cascade, confidence, reason
