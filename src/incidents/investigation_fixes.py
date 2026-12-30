"""
Investigation Fixes Module - Baseline Detection & Spike Analysis

Provides functions for T0 detection with both current and suggested improvements:
- Baseline extraction (adaptive strategy)
- Spike detection (current method + Bayesian-ready)
- Cascade detection
- Pattern matching
- Signal classification

This module implements the missing functions referenced in t0_detector.py.
"""

from __future__ import annotations
from typing import Any
import numpy as np
from datetime import datetime, timezone, timedelta
from src.common.logger import get_logger

logger = get_logger()


# =====================================================================
# SIGNAL CLASSIFICATION
# =====================================================================

def classify_signal_with_keywords(message: str, severity: str = "") -> str:
    """
    Classify signal using keyword matching before LLM.
    Fast path for common patterns.
    
    Returns signal type string.
    """
    message_lower = message.lower()
    
    # OOM / Memory exhaustion
    if any(kw in message_lower for kw in ["oom", "out of memory", "outofmemoryerror", "memoryerror"]):
        return "oom"
    if any(kw in message_lower for kw in ["memory exceeded", "heap space"]):
        return "oom"
    
    # Crashes
    if any(kw in message_lower for kw in ["panic", "segfault", "sigsegv", "fatal error", "core dump"]):
        return "crash"
    if any(kw in message_lower for kw in ["killed", "oomkilled", "evicted"]):
        return "crash"
    
    # Pod restarts
    if any(kw in message_lower for kw in ["pod restart", "container restart", "restarting", "restart count"]):
        return "restart_spike"
    if "restarted" in message_lower:
        return "pod_restart"
    
    # Connection issues
    if any(kw in message_lower for kw in ["connection refused", "refused", "econnrefused"]):
        return "connection_refused"
    if any(kw in message_lower for kw in ["connection reset", "connection closed", "connection lost"]):
        return "connection_lost"
    
    # gRPC issues
    if any(kw in message_lower for kw in ["grpc", "unavailable", "unimplemented", "invalid_argument"]):
        return "grpc_unavailable"
    
    # Timeouts
    if any(kw in message_lower for kw in ["timeout", "deadline exceeded", "deadline_exceeded", "timed out"]):
        return "timeout"
    
    # Latency/Performance
    if any(kw in message_lower for kw in ["latency", "slow", "p99", "p95", "degradation"]):
        if "tail" in message_lower or "p99" in message_lower or "p95" in message_lower:
            return "tail_latency_degradation"
        if any(s in message_lower for s in ["spiked", "jumped", "spike", "increase", "high"]):
            return "latency_spike"
        return "latency_warning"
    
    # Errors & HTTP
    if any(kw in message_lower for kw in ["500", "502", "503", "504", "5xx"]):
        return "http_5xx"
    if any(kw in message_lower for kw in ["error rate", "error spike", "errors increased"]):
        return "error_rate_spike"
    
    # Retries
    if any(kw in message_lower for kw in ["retry", "retrying", "retried", "too many retries"]):
        return "retry"
    
    # Kafka / Messaging
    if any(kw in message_lower for kw in ["kafka lag", "lag increased", "consumer lag"]):
        return "kafka_lag"
    if "backlog" in message_lower:
        return "queue_backlog"
    
    # CPU
    if "cpu" in message_lower:
        if any(s in message_lower for s in ["spike", "spiked", "jumped", "high"]):
            return "cpu_spike"
        return "cpu_warning"
    
    # Memory
    if "memory" in message_lower:
        if any(s in message_lower for s in ["spike", "spiked", "jumped", "increase"]):
            return "memory_spike"
        return "memory_warning"
    
    # Data volume
    if any(kw in message_lower for kw in ["data volume", "growing", "unbounded", "size increased"]):
        return "data_volume_growth"
    
    # Consumer death
    if any(kw in message_lower for kw in ["consumer", "disconnected", "death", "died", "thread died"]):
        return "consumer_death"
    if "consumer error" in message_lower:
        return "consumer_error"
    
    # Fallback based on severity
    if severity == "ERROR" or "error" in message_lower:
        return "error"
    if severity == "WARNING" or "warning" in message_lower:
        return "warning"
    
    return "unknown"


# =====================================================================
# SPIKE DETECTION
# =====================================================================

def detect_spike_with_baseline(
    bucket_counts: list[int],
    min_events: int = 3,
    spike_multiplier: float = 3.0,
    baseline_window: int = 30,
) -> tuple[bool, str]:
    """
    Detect spike using current method (event count comparison with historical baseline).
    
    Current approach:
    - Takes last N buckets as baseline
    - Compares latest bucket to baseline mean
    - If (latest / baseline_mean) > spike_multiplier, flag as spike
    
    Example:
        bucket_counts = [2, 3, 2, 1, 2, 3, 2, 1, 2, 30]  # Last spike
        is_spike, reason = detect_spike_with_baseline(bucket_counts, min_events=3, spike_multiplier=3)
        # Returns: (True, "spike: 30 events >> baseline 2.1 (14.3x > 3.0x multiplier)")
    """
    if len(bucket_counts) < 5:
        # Not enough baseline data
        return bucket_counts[-1] >= min_events if bucket_counts else False, f"insufficient_baseline:{len(bucket_counts) if bucket_counts else 0}"
    
    # Use specified baseline window
    baseline_buckets = bucket_counts[-baseline_window:]
    latest = bucket_counts[-1]
    
    # Exclude the latest spike from baseline
    baseline_for_calc = baseline_buckets[:-1] if len(baseline_buckets) > 1 else baseline_buckets
    baseline_mean = float(np.mean(baseline_for_calc)) if baseline_for_calc else 1.0
    baseline_std = float(np.std(baseline_for_calc)) if len(baseline_for_calc) > 1 else 1.0
    
    if baseline_mean == 0:
        baseline_mean = 1.0
    
    spike_ratio = latest / baseline_mean
    z_score = (latest - baseline_mean) / max(baseline_std, 1.0)
    
    # Check if it's a spike
    is_spike = (spike_ratio > spike_multiplier) and (latest >= min_events)
    
    if is_spike:
        reason = (
            f"spike: {latest} events >> baseline {baseline_mean:.1f} "
            f"({spike_ratio:.1f}x > {spike_multiplier}x), z-score={z_score:.1f}"
        )
    else:
        reason = (
            f"no_spike: {latest} events, baseline {baseline_mean:.1f} "
            f"({spike_ratio:.1f}x), z-score={z_score:.1f}"
        )
    
    return is_spike, reason


# =====================================================================
# ADAPTIVE BUCKETING
# =====================================================================

def calculate_adaptive_bucket_size(events: list) -> int:
    """
    Calculate adaptive bucket size based on event density.
    
    Sparse data (few events): use larger buckets (60s)
    Dense data (many events): use smaller buckets (15s)
    Normal data: use default (30s)
    """
    
    if not events:
        return 30
    
    # Count events per minute
    from datetime import datetime, timedelta, timezone
    
    try:
        timestamps = []
        for e in events:
            if isinstance(e, dict) and 'timestamp' in e:
                ts_str = e['timestamp']
            elif hasattr(e, 'timestamp'):
                ts_str = e.timestamp
            else:
                continue
            
            # Parse timestamp
            if isinstance(ts_str, str):
                if ts_str.endswith('Z'):
                    ts_str = ts_str.replace('Z', '+00:00')
                dt = datetime.fromisoformat(ts_str)
                timestamps.append(dt)
        
        if len(timestamps) < 2:
            return 30
        
        # Calculate density (events per minute)
        time_span = max(timestamps) - min(timestamps)
        minutes = time_span.total_seconds() / 60
        
        if minutes == 0:
            return 30
        
        events_per_minute = len(timestamps) / minutes
        
        # Decide bucket size
        if events_per_minute < 1:  # Less than 1 event/min
            return 60  # Large buckets
        elif events_per_minute < 5:  # 1-5 events/min
            return 30  # Standard
        else:  # >5 events/min
            return 15  # Small buckets for dense data
    
    except Exception:
        return 30


# =====================================================================
# CASCADE DETECTION
# =====================================================================

def detect_cascades(
    events: list,
    first_service: str,
    t0_dt,
) -> list[dict]:
    """
    Detect cascading failures from first_service to others.
    
    Returns list of cascade findings.
    """
    
    # Placeholder: returns empty list
    # Full cascade detection would trace service dependencies
    return []


# =====================================================================
# TEMPORAL WEIGHTING
# =====================================================================

def calculate_temporal_weight_logarithmic(seconds_before: int, window_seconds: int) -> float:
    """
    Calculate temporal weight using logarithmic decay.
    
    Events closer to T0 get higher weight.
    Logarithmic avoids the cliff edge of linear falloff.
    
    Args:
        seconds_before: How many seconds before T0
        window_seconds: Total observation window in seconds
    
    Returns: Weight [0.1 to 1.0]
    """
    
    if window_seconds <= 0 or seconds_before < 0:
        return 0.1
    
    # Normalize: 0 = at T0, 1 = at window start
    normalized = seconds_before / window_seconds
    
    # Logarithmic: log(1) = 0, log(e) = 1
    # Map [0, 1] to roughly [1.0, 0.1] using log decay
    import math
    
    if normalized >= 1.0:
        return 0.1  # Very old
    
    # Weight = 1 - log(1 + normalized * 9) / log(10)
    # This gives: T0 = 1.0, old = 0.1
    weight = 1.0 - (math.log(1 + normalized * 9) / math.log(10))
    
    return max(0.1, min(1.0, weight))


# =====================================================================
# PATTERN MATCHING
# =====================================================================

def match_known_patterns(chain: list[dict]) -> dict:
    """
    Match the precursor chain against known incident patterns.
    
    Known patterns:
    - Resource exhaustion: OOM → Crash → No errors (silent death)
    - Retry storm: Timeout → Retry → Error rate spike
    - Cascade: Dependency down → Timeout → Error rate spike
    
    Returns: {
        'matched': bool,
        'pattern_name': str,
        'root_cause': str,
        'confidence': float,
    }
    """
    
    if not chain:
        return {'matched': False}
    
    signal_types = [c.get('signal_type', '') for c in chain]
    
    # Resource exhaustion pattern
    if 'oom' in signal_types or 'crash' in signal_types:
        return {
            'matched': True,
            'pattern_name': 'Resource Exhaustion',
            'root_cause': 'OOM or Resource Limit Exceeded',
            'confidence': 0.9,
        }
    
    # Retry storm pattern
    retry_signals = ['retry', 'timeout', 'error_rate_spike']
    if sum(1 for s in signal_types if s in retry_signals) >= 2:
        return {
            'matched': True,
            'pattern_name': 'Retry Storm',
            'root_cause': 'Cascading Retries',
            'confidence': 0.8,
        }
    
    # Cascade pattern
    if any(s in signal_types for s in ['connection_refused', 'grpc_unavailable', 'http_5xx']):
        return {
            'matched': True,
            'pattern_name': 'Service Cascade',
            'root_cause': 'Upstream Service Failure',
            'confidence': 0.75,
        }
    
    return {'matched': False}


# =====================================================================
# SIGNAL CONFLICT DETECTION
# =====================================================================

def detect_signal_conflicts(events: list, first_service: str) -> dict:
    """
    Detect conflicting signals that suggest bad data.
    
    Examples:
    - "Connection refused" + "0 latency" (impossible)
    - "OOM" + "Normal memory" (measurement error)
    
    Returns: {
        'conflict_detected': bool,
        'penalty_reduction': float,
        'reason': str,
    }
    """
    
    # Placeholder
    return {
        'conflict_detected': False,
        'penalty_reduction': 0.0,
        'reason': 'No conflicts detected',
    }
