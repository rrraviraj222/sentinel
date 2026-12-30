from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from typing import Any

from src.incidents.incident_config import (
    get_signal_weights, get_signal_priority,
    get_t0_config, get_expansion_steps, get_confidence_threshold,
    get_metric_threshold,
)
from src.common.logger import get_logger

# New: Bayesian + CUSUM detectors (backward compatible)
try:
    from src.incidents.baseline_manager import (
        get_baseline_adaptive, get_baseline_from_buckets,
        calculate_z_score, get_persistent_baseline,
        get_baseline_with_persistence,
    )
    from src.incidents.ensemble_detector import run_ensemble_detection
    ENSEMBLE_AVAILABLE = True
except ImportError:
    ENSEMBLE_AVAILABLE = False

try:
    from src.core.investigation_id import get_investigation_id, get_investigation_dir
except ImportError:
    def get_investigation_id():
        return None
    def get_investigation_dir():
        return None

logger = get_logger()


# =========================================================
# DATA MODEL
# =========================================================

@dataclass
class IncidentEvent:
    timestamp: str
    service: str
    severity: str = "ERROR"
    message: str = ""
    signal_type: str = "error"
    trace_id: str = ""
    component: str = ""          # specific component (e.g., order-service-compute)
    canonical_service: str = ""  # parent service (e.g., order-service)
    metadata: dict[str, Any] | None = None


@dataclass
class TimeBucket:
    bucket_start: str
    total_events: int
    service_counts: dict[str, int]
    signal_counts: dict[str, int]


@dataclass
class T0Result:
    t0: str | None
    first_abnormal_service: str | None
    first_abnormal_signal: str | None
    confidence: float
    reason: str
    focused_windows: dict[str, dict[str, str]]
    precursor_events: list[dict[str, Any]]
    buckets: list[dict[str, Any]]
    ranked_services: list[dict[str, Any]]
    temporal_precursor_chain: list[dict[str, Any]]


# =========================================================
# TIME HELPERS
# =========================================================

def _parse_ts(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _floor_time(dt: datetime, bucket_seconds: int) -> datetime:
    epoch = int(dt.timestamp())
    floored = epoch - (epoch % bucket_seconds)
    return datetime.fromtimestamp(floored, tz=timezone.utc)


# =========================================================
# NORMALIZATION
# =========================================================

def normalize_event(raw: dict[str, Any]) -> IncidentEvent:
    message = str(
        raw.get("message")
        or raw.get("textPayload")
        or raw.get("payload")
        or ""
    )
    service = (
        raw.get("service")
        or raw.get("service_name")
        or raw.get("container_name")
        or raw.get("resource", {}).get("labels", {}).get("container_name")
        or "unknown"
    )
    severity = str(raw.get("severity") or "ERROR").upper()
    timestamp = (
        raw.get("timestamp")
        or raw.get("time")
        or raw.get("created_at")
        or _iso(datetime.now(timezone.utc))
    )
    trace_id = raw.get("trace_id") or raw.get("trace") or ""
    existing_signal = raw.get("signal_type", "")
    # Treat empty string same as unknown — ensures _batch_classify_events picks it up
    if not existing_signal or existing_signal == "unknown":
        signal_type = classify_signal(message=message, severity=severity)
    else:
        signal_type = existing_signal

    # Component resolution: extract component from pod/container name
    # e.g., "order-service-compute-7f8b9c" → component="order-service-compute"
    pod_name = (
        raw.get("pod_name")
        or raw.get("resource", {}).get("labels", {}).get("pod_name")
        or raw.get("resource", {}).get("labels", {}).get("k8s-pod/name")
        or ""
    )
    component, canonical = _resolve_component(service, pod_name)

    return IncidentEvent(
        timestamp=timestamp,
        service=service,
        severity=severity,
        message=message,
        signal_type=signal_type,
        trace_id=trace_id,
        component=component,
        canonical_service=canonical,
        metadata=raw,
    )


# =========================================================
# COMPONENT RESOLUTION
# =========================================================

# Cache: service_name → (component, canonical)
_component_cache: dict[str, tuple[str, str]] = {}

# Registry component index: container_name → canonical_service (built lazily)
_registry_component_index: dict[str, str] | None = None


def _build_registry_component_index() -> dict[str, str]:
    """Build a reverse index: container/component name → canonical service name from registry."""
    global _registry_component_index
    if _registry_component_index is not None:
        return _registry_component_index

    index: dict[str, str] = {}
    try:
        from src.pipeline.service_registry import _load
        registry = _load()
        for ns_data in registry.values():
            if not isinstance(ns_data, dict) or "services" not in ns_data:
                continue
            for canonical, row in ns_data.get("services", {}).items():
                # The service itself
                index[canonical] = canonical
                k8s_name = row.get("k8s_and_prometheus", "")
                if k8s_name:
                    index[k8s_name] = canonical
                # All registered components
                for comp_name in row.get("components", {}):
                    index[comp_name] = canonical
    except Exception:
        pass

    _registry_component_index = index
    return index


def _resolve_component(service: str, pod_name: str = "") -> tuple[str, str]:
    """
    Resolve a service/pod name to (component, canonical_service).
    
    Uses registry component index as primary path.
    Falls back to name heuristics for unknown containers.

    Examples:
        service="order-service-compute" → ("order-service-compute", "order-service")
        service="order-service"         → ("order-service", "order-service")
        pod_name="order-service-compute-7f8b9c-abc12" → ("order-service-compute", "order-service")
    
    Returns: (component_name, canonical_service_name)
    """
    # Check cache first
    cache_key = f"{service}|{pod_name}"
    if cache_key in _component_cache:
        return _component_cache[cache_key]

    index = _build_registry_component_index()

    # Try direct lookup of service name
    if service in index:
        canonical = index[service]
        result = (service, canonical)
        _component_cache[cache_key] = result
        return result

    # Try to extract component from pod name
    component = ""
    canonical = service

    if pod_name:
        # Strip K8s random suffix: try progressively shorter prefixes
        # Pod: order-service-compute-7f8b9c-abc12
        parts = pod_name.split("-")
        for end_idx in range(len(parts), 1, -1):
            candidate = "-".join(parts[:end_idx])
            if candidate in index:
                component = candidate
                canonical = index[candidate]
                break

    # If pod_name didn't resolve, try the service name in index
    if not component and service in index:
        component = service
        canonical = index[service]

    # If still no match, service IS the canonical
    if not component:
        component = service
        canonical = service

    result = (component, canonical)
    _component_cache[cache_key] = result
    return result


# =========================================================
# SIGNAL CLASSIFIER
# =========================================================

# message[:120] -> (signal_type, severity_score)
_signal_cache: dict[str, tuple[str, float]] = {}


def classify_signal(message: str, severity: str = "") -> str:
    """
    Light classification with keyword pre-filtering + LLM fallback.
    P0 Fix #1: Keywords catch OOM, crash, eviction before LLM (no wait).
    """
    from src.incidents.investigation_fixes import classify_signal_with_keywords
    
    # Check cache first
    cached = _signal_cache.get(message[:120])
    if cached:
        return cached[0]
    
    # Use enhanced keyword + severity classification
    return classify_signal_with_keywords(message, severity)


def _batch_classify_events(events: list) -> None:
    """
    Classify all events with signal_type='unknown' or 'error'/'warning' in a single LLM call.
    Updates event.signal_type in-place and populates _signal_cache.
    """
    to_classify = [
        ev for ev in events
        if ev.signal_type in ("unknown", "error", "warning")
        and ev.message
        and ev.message[:120] not in _signal_cache
    ]

    if not to_classify:
        for ev in events:
            cached = _signal_cache.get(ev.message[:120])
            if cached:
                object.__setattr__(ev, "signal_type", cached)
        return

    try:
        from langchain_core.prompts import ChatPromptTemplate
        from pydantic import BaseModel, Field
        from typing import Literal
        from src.core.llm import get_chat_llm

        class EventSignal(BaseModel):
            index: int
            signal: str = Field(
                description="Signal type string - use existing types when they fit, or invent a specific descriptive type if none fit"
            )
            severity_score: float = Field(
                default=0.5, ge=0.0, le=1.0,
                description="How strongly this signal indicates a problem: 1.0=definitive root cause evidence, 0.5=notable anomaly, 0.1=noise/healthy"
            )

        class BatchSignals(BaseModel):
            items: list[EventSignal]

        unique_msgs: dict[str, int] = {}
        batch_items = []
        for i, ev in enumerate(to_classify):
            key = ev.message[:120]
            if key not in unique_msgs:
                unique_msgs[key] = i
                batch_items.append(f"{i}: [{ev.severity}] {ev.message[:200]}")

        prompt = ChatPromptTemplate.from_messages([
            ("system", """You are an SRE signal classifier. For each infrastructure log or metric message, return the index and the most specific signal type that describes what is happening.

Signal types and when to use each:
- oom: the process ran out of allocatable memory and could not continue
- memory_spike: memory usage increased sharply and suddenly (large delta in short time)
- memory_warning: memory usage is elevated but stable, not a sudden spike
- cpu_spike: CPU usage increased sharply and suddenly
- cpu_warning: CPU usage is elevated but stable
- restart_spike: multiple pod or container restarts occurred in a short window
- pod_restart: a single pod or container restarted
- tail_latency_degradation: high-percentile latency (p95/p99) is degraded
- latency_spike: latency increased sharply and suddenly
- latency_warning: latency is elevated but not a sudden spike
- latency: generic latency signal that does not fit spike or warning
- error_rate_spike: the rate of errors increased sharply
- error_rate_warning: error rate is elevated but not a sudden spike
- timeout: an operation exceeded its time limit or deadline
- connection_refused: a service or socket refused the connection
- grpc_unavailable: a gRPC call returned UNAVAILABLE or the channel is not ready
- retry: an operation is being retried after failure
- http_5xx: an HTTP request received a 5xx response code
- kafka_lag: a Kafka consumer is falling behind the producer
- crash: a process terminated abnormally (panic, segfault, unhandled exception causing exit)
- consumer_death: an async message consumer stopped processing entirely (thread died, connection to queue lost)
- consumer_error: a message consumer failed to process a specific message but is still running
- data_volume_growth: data is growing without bound (table size, cache size, payload size)
- error: the message indicates an error condition but does not match any specific signal above
- warning: the message indicates a warning condition but does not match any specific signal above
- unknown: the signal type cannot be determined from the message

Choose the MOST SPECIFIC type. If a message clearly shows OOM, classify as oom not error.
If a consumer thread died, classify as consumer_death not crash."""),
            ("human", "{items}"),
        ])

        llm = get_chat_llm().with_structured_output(BatchSignals)
        result: BatchSignals = (prompt | llm).invoke({
            "items": "\n".join(batch_items[:80]),
        })

        result_map = {item.index: (item.signal, item.severity_score) for item in result.items}
        for i, ev in enumerate(to_classify):
            key = ev.message[:120]
            entry = result_map.get(i) or _signal_cache.get(key) or (ev.signal_type, 0.5)
            _signal_cache[key] = entry

    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"[t0] batch signal classify failed: {e}")

    # Apply cache to all events
    for ev in events:
        cached = _signal_cache.get(ev.message[:120])
        if cached:
            object.__setattr__(ev, "signal_type", cached[0])
            object.__setattr__(ev, "_llm_score", cached[1])


# =========================================================
# BUCKET EVENTS
# =========================================================

def bucket_events(
    events: list[IncidentEvent],
    bucket_seconds: int = 30,
) -> list[TimeBucket]:
    bucket_map: dict[datetime, list[IncidentEvent]] = defaultdict(list)
    for event in events:
        bucket_start = _floor_time(_parse_ts(event.timestamp), bucket_seconds)
        bucket_map[bucket_start].append(event)

    buckets = []
    for bucket_start in sorted(bucket_map.keys()):
        items = bucket_map[bucket_start]
        service_counts: dict[str, int] = defaultdict(int)
        signal_counts: dict[str, int] = defaultdict(int)
        for item in items:
            service_counts[item.service] += 1
            signal_counts[item.signal_type] += 1
        buckets.append(TimeBucket(
            bucket_start=_iso(bucket_start),
            total_events=len(items),
            service_counts=dict(service_counts),
            signal_counts=dict(signal_counts),
        ))
    return buckets


# =========================================================
# PER-SERVICE BUCKETING — detect subtle spikes in quiet components
# =========================================================

def detect_t0_bucket_per_service(
    events: list[IncidentEvent],
    bucket_seconds: int = 30,
    min_events: int = 2,
) -> TimeBucket | None:
    """
    Run spike detection SEPARATELY for each service/component.

    Why: A subtle spike in a quiet component (e.g., -outbox going from 0 to 5 events)
    gets hidden when combined with a noisy component (e.g., -api with 200 events/bucket).
    Per-service bucketing detects this by giving each service its own baseline.

    Returns the bucket (with full service_counts) corresponding to the earliest
    per-service spike, or None if no per-service spike is found.
    """
    if not events or not ENSEMBLE_AVAILABLE:
        return None

    import statistics

    # Group events by service
    service_events: dict[str, list[IncidentEvent]] = defaultdict(list)
    for ev in events:
        service_events[ev.service].append(ev)

    # Skip if only one service (combined approach is equivalent)
    if len(service_events) <= 1:
        return None

    earliest_spike_time: datetime | None = None
    earliest_spike_service: str | None = None

    for service, svc_events in service_events.items():
        # Create per-service buckets
        svc_bucket_map: dict[datetime, int] = defaultdict(int)
        for ev in svc_events:
            bucket_start = _floor_time(_parse_ts(ev.timestamp), bucket_seconds)
            svc_bucket_map[bucket_start] += 1

        if not svc_bucket_map:
            continue

        sorted_times = sorted(svc_bucket_map.keys())
        svc_counts = [svc_bucket_map[t] for t in sorted_times]

        # Need enough buckets to establish a baseline
        if len(svc_counts) < 3:
            continue

        # Use first half as baseline
        baseline_end = max(3, len(svc_counts) // 2)
        baseline_counts = svc_counts[:baseline_end]

        baseline_mean = statistics.mean(baseline_counts)
        baseline_std = (
            statistics.stdev(baseline_counts)
            if len(baseline_counts) > 1 and statistics.stdev(baseline_counts) > 0
            else max(baseline_mean * 0.5, 0.5)
        )

        baseline = {
            "mean": baseline_mean,
            "std": baseline_std,
            "source": "per_service_computed",
        }

        # Scan from baseline_end onwards for spikes
        for scan_idx in range(baseline_end, len(svc_counts)):
            current_count = svc_counts[scan_idx]
            if current_count < min_events:
                continue

            # Quick z-score pre-check — skip obviously normal buckets
            z = (current_count - baseline_mean) / baseline_std if baseline_std > 0 else 0
            if z < 2.0:
                continue

            # Run ensemble on this service's data
            try:
                result = run_ensemble_detection(
                    current_count,
                    baseline,
                    historical_values=svc_counts[max(0, scan_idx - 10):scan_idx],
                    bucket_counts=svc_counts[:scan_idx + 1],
                    enable_algorithms={"bayesian_spike", "cusum", "cusum_spike", "z_score"},
                )

                if result["is_anomaly"] and result["ensemble_confidence"] >= 0.70:
                    spike_time = sorted_times[scan_idx]
                    logger.info(
                        f"[t0_per_service] SPIKE in '{service}' at {_iso(spike_time)} | "
                        f"count={current_count} vs baseline_mean={baseline_mean:.1f} | "
                        f"confidence={result['ensemble_confidence']:.2f} | "
                        f"agreement={result['algorithms_agreement_count']}/{result['total_algorithms']}"
                    )
                    if earliest_spike_time is None or spike_time < earliest_spike_time:
                        earliest_spike_time = spike_time
                        earliest_spike_service = service
                    break  # Found spike for this service, move on
            except Exception as e:
                logger.warning(f"[t0_per_service] ensemble failed for {service}: {e}")
                continue

    if earliest_spike_time is None:
        return None

    # Build a full TimeBucket at the spike time (including ALL services' events in that bucket)
    bucket_end = earliest_spike_time + timedelta(seconds=bucket_seconds)
    service_counts: dict[str, int] = defaultdict(int)
    signal_counts: dict[str, int] = defaultdict(int)
    total = 0
    for ev in events:
        ev_dt = _parse_ts(ev.timestamp)
        if earliest_spike_time <= ev_dt < bucket_end:
            service_counts[ev.service] += 1
            signal_counts[ev.signal_type] += 1
            total += 1

    logger.info(
        f"[t0_per_service] earliest spike: service='{earliest_spike_service}' "
        f"at {_iso(earliest_spike_time)} | total_events_in_bucket={total}"
    )

    return TimeBucket(
        bucket_start=_iso(earliest_spike_time),
        total_events=total,
        service_counts=dict(service_counts),
        signal_counts=dict(signal_counts),
    )


# =========================================================
# DETECT FIRST ABNORMAL BUCKET (combined approach)
# =========================================================

def detect_t0_bucket(
    buckets: list[TimeBucket],
    min_events: int = 3,
    spike_multiplier: float = 3.0,
    events: list | None = None,
    _inv_trace=None,
) -> TimeBucket | None:
    """
    Find first abnormal bucket with P0 + P1 fixes + NEW: Bayesian detection.
    P0: Require 3+ consecutive buckets ABOVE baseline (not single event).
    P1: Use adaptive bucket sizing based on event density.
    NEW: Use Bayesian change point detection (backward compatible).
    """
    if not buckets:
        return None

    try:
        from src.incidents.investigation_fixes import (
            detect_spike_with_baseline, calculate_adaptive_bucket_size
        )
    except ImportError:
        detect_spike_with_baseline = None
        calculate_adaptive_bucket_size = None
    
    # P1: Adaptive bucket sizing based on event density
    if events and calculate_adaptive_bucket_size:
        try:
            adaptive_size = calculate_adaptive_bucket_size(events)
            if adaptive_size != 30:
                logger.info(f"[t0] adaptive bucket size: {adaptive_size}s")
        except Exception:
            pass
    
    bucket_counts = [b.total_events for b in buckets]
    if len(bucket_counts) < 5:
        if bucket_counts and bucket_counts[-1] >= min_events:
            return buckets[-1]
        return None
    
    # NEW: Try Bayesian detection first (if available)
    is_spike = False
    spike_bucket_idx = None
    reason = "Fallback method"
    
    if ENSEMBLE_AVAILABLE:
        try:
            # Fix 3: Time-of-day seasonality — extract timestamps and current hour
            bucket_timestamps = [b.bucket_start for b in buckets]
            try:
                current_hour = _parse_ts(bucket_timestamps[-1]).hour
            except Exception:
                current_hour = None
            
            # FIXED: Scan ALL buckets to find the FIRST spike, not just the last one.
            # The incident may have started in the middle of the window, not at the end.
            # Use first 50% of buckets as baseline, then check remaining for spikes.
            baseline_end = max(5, len(buckets) // 2)
            baseline_counts = bucket_counts[:baseline_end]
            
            # Compute baseline from the first half (assumed normal)
            import statistics
            if len(baseline_counts) >= 3:
                baseline_mean = statistics.mean(baseline_counts)
                baseline_std = statistics.stdev(baseline_counts) if len(baseline_counts) > 1 else baseline_mean * 0.5
            else:
                baseline_mean = sum(baseline_counts) / max(len(baseline_counts), 1)
                baseline_std = baseline_mean * 0.5
            
            # Scan from baseline_end onwards for the first abnormal bucket
            for scan_idx in range(baseline_end, len(buckets)):
                scan_bucket = buckets[scan_idx]
                if scan_bucket.total_events < min_events:
                    continue
                
                # Determine primary service for this bucket
                primary_service = ""
                if scan_bucket.service_counts:
                    primary_service = max(scan_bucket.service_counts, key=scan_bucket.service_counts.get)
                
                # Determine dominant signal type
                primary_signal = "event_rate"
                if scan_bucket.signal_counts:
                    primary_signal = max(scan_bucket.signal_counts, key=scan_bucket.signal_counts.get)
                
                # Get baseline (persistent or computed)
                if primary_service:
                    baseline = get_baseline_with_persistence(
                        service=primary_service,
                        signal_type=primary_signal,
                        bucket_counts=bucket_counts[:scan_idx],
                        bucket_timestamps=bucket_timestamps[:scan_idx],
                        current_hour=current_hour,
                    )
                else:
                    baseline = get_baseline_from_buckets(
                        bucket_counts[:scan_idx],
                        lookback_buckets=30,
                        bucket_timestamps=bucket_timestamps[:scan_idx],
                        current_hour=current_hour,
                    )
                
                current_count = bucket_counts[scan_idx]
                
                # Multi-signal correlation
                signal_scores = None
                if scan_bucket.signal_counts and len(scan_bucket.signal_counts) >= 2:
                    total_signals = sum(scan_bucket.signal_counts.values())
                    if total_signals > 0:
                        signal_scores = {
                            sig: min(1.0, count / max(baseline.get("mean", 2.0), 1.0))
                            for sig, count in scan_bucket.signal_counts.items()
                        }
                
                result = run_ensemble_detection(
                    current_count,
                    baseline,
                    historical_values=bucket_counts[max(0, scan_idx-10):scan_idx],
                    bucket_counts=bucket_counts[:scan_idx+1],
                    enable_algorithms={"bayesian_spike", "cusum", "cusum_spike", "z_score"},
                    signal_scores=signal_scores,
                )
                
                reason = (
                    f"Ensemble: {result['ensemble_confidence']:.2f} confidence"
                    f" (correlation_boost={result.get('correlation_boost', 1.0):.2f})"
                    f" baseline_source={result.get('baseline_source', baseline.get('source', 'unknown'))}"
                )
                
                logger.info(
                    f"[t0_ensemble] {reason} | votes={result['votes']} | "
                    f"agreement={result['algorithms_agreement_count']}/{result['total_algorithms']} | "
                    f"service={primary_service} | signal={primary_signal}"
                )
                
                # Trace: log ensemble result for this bucket
                if _inv_trace and (result["is_anomaly"] or scan_idx < baseline_end + 5):
                    try:
                        _inv_trace.section(f"T0: ENSEMBLE BUCKET {scan_bucket.bucket_start[:19]}", data={
                            "Bucket time": scan_bucket.bucket_start,
                            "Events": current_count,
                            "Primary service": primary_service,
                            "Primary signal": primary_signal,
                            "Baseline mean": round(baseline.get("mean", 0), 2),
                            "Baseline std": round(baseline.get("std", 0), 2),
                            "Baseline source": baseline.get("source", "computed"),
                            "Ensemble confidence": round(result["ensemble_confidence"], 3),
                            "Is anomaly": result["is_anomaly"],
                            "Votes": result["votes"],
                            "Agreement": f"{result['algorithms_agreement_count']}/{result['total_algorithms']}",
                            "Algorithm scores": result.get("algorithm_scores", {}),
                            "Correlation boost": result.get("correlation_boost", 1.0),
                            "Signal scores": signal_scores or {},
                        })
                    except Exception:
                        pass

                if result["is_anomaly"] and result["ensemble_confidence"] >= 0.70:
                    is_spike = True
                    spike_bucket_idx = scan_idx
                    break  # Found the FIRST spike — stop scanning
            
        except Exception as e:
            logger.warning(f"[t0_ensemble] fallback to legacy method: {e}")
            is_spike = False
    
    # Fallback: Use legacy method if Bayesian not available or failed
    if not is_spike and detect_spike_with_baseline:
        try:
            is_spike, reason = detect_spike_with_baseline(
                bucket_counts,
                min_events=min_events,
                spike_multiplier=spike_multiplier,
                baseline_window=30,
            )
            logger.info(f"[t0_legacy] spike detection: {is_spike}, {reason}")
        except Exception:
            pass
    
    logger.info(f"[t0] final spike decision: {is_spike}, {reason}")
    
    if is_spike:
        if spike_bucket_idx is not None:
            return buckets[spike_bucket_idx]
        # Legacy fallback path
        for i, bucket in enumerate(reversed(buckets)):
            if bucket.total_events >= min_events:
                return bucket
    
    return None


# =========================================================
# BUILD FOCUSED WINDOWS
# =========================================================

def build_focused_windows(t0: str) -> dict[str, dict[str, str]]:
    t0_dt = _parse_ts(t0)
    return {
        "wide": {
            "start": _iso(t0_dt - timedelta(minutes=2)),
            "end": _iso(t0_dt + timedelta(minutes=2)),
        },
        "tight": {
            "start": _iso(t0_dt - timedelta(seconds=15)),
            "end": _iso(t0_dt + timedelta(seconds=15)),
        },
        "before": {
            "start": _iso(t0_dt - timedelta(minutes=2)),
            "end": _iso(t0_dt),
        },
        "after": {
            "start": _iso(t0_dt),
            "end": _iso(t0_dt + timedelta(minutes=2)),
        },
    }


# =========================================================
# PRECURSOR EXTRACTION
# =========================================================

def extract_precursors(
    events: list[IncidentEvent],
    t0: str,
    lookback_seconds: int = 120,
    lookahead_seconds: int = 30,
) -> list[dict[str, Any]]:
    t0_dt = _parse_ts(t0)
    start = t0_dt - timedelta(seconds=lookback_seconds)
    end = t0_dt + timedelta(seconds=lookahead_seconds)

    filtered = sorted(
        [e for e in events if start <= _parse_ts(e.timestamp) <= end],
        key=lambda e: _parse_ts(e.timestamp),
    )

    seen_signals: set[tuple[str, str]] = set()
    precursors = []
    for event in filtered:
        key = (event.service, event.signal_type)
        if key in seen_signals:
            continue
        seen_signals.add(key)
        precursors.append({
            "timestamp": event.timestamp,
            "service": event.service,
            "signal_type": event.signal_type,
            "severity": event.severity,
            "message": event.message[:300],
            "trace_id": event.trace_id,
        })

    precursors.sort(
        key=lambda e: (
            _SIGNAL_PRIORITY.get(e["signal_type"], 999),
            e["timestamp"],
        )
    )
    return precursors[:30]


# =========================================================
# TEMPORAL PRECURSOR CHAIN
# =========================================================

_SIGNAL_WEIGHTS    = get_signal_weights()
_SIGNAL_PRIORITY   = get_signal_priority()
_TEMPORAL_SIGNAL_WEIGHTS = _SIGNAL_WEIGHTS

_SIGNAL_TO_CATEGORY: dict[str, str] = {
    "oom":                      "RESOURCE_EXHAUSTION",
    "memory_spike":             "RESOURCE_EXHAUSTION",
    "memory_warning":           "RESOURCE_EXHAUSTION",
    "cpu_spike":                "RESOURCE_EXHAUSTION",
    "cpu_warning":              "RESOURCE_EXHAUSTION",
    "crash":                    "PROCESS_CRASH",
    "restart_spike":            "PROCESS_CRASH",
    "pod_restart":              "PROCESS_CRASH",
    "consumer_death":           "CONSUMER_DEATH",
    "consumer_error":           "CONSUMER_DEATH",
    "consumer_disconnected":    "CONSUMER_DEATH",
    "kafka_lag":                "BACKPRESSURE",
    "queue_backlog":            "BACKPRESSURE",
    "retry":                    "RETRY_STORM",
    "messages_unacknowledged_stuck": "RETRY_STORM",
    "timeout":                  "TIMEOUT_AMPLIFICATION",
    "grpc_unavailable":         "TIMEOUT_AMPLIFICATION",
    "latency_spike":            "TIMEOUT_AMPLIFICATION",
    "latency_warning":          "TIMEOUT_AMPLIFICATION",
    "latency":                  "TIMEOUT_AMPLIFICATION",
    "tail_latency_degradation": "TIMEOUT_AMPLIFICATION",
    "grpc_latency_spike":       "TIMEOUT_AMPLIFICATION",
    "grpc_latency_warning":     "TIMEOUT_AMPLIFICATION",
    "http_5xx":                 "DEPENDENCY_UNAVAILABLE",
    "connection_refused":       "DEPENDENCY_UNAVAILABLE",
    "connection_lost":          "DEPENDENCY_UNAVAILABLE",
    "broker_unreachable":       "DEPENDENCY_UNAVAILABLE",
    "error_rate_spike":         "DEPENDENCY_UNAVAILABLE",
    "error_rate_warning":       "DEPENDENCY_UNAVAILABLE",
    "data_volume_growth":       "DATA_VOLUME_GROWTH",
    "error":                    "DEPENDENCY_UNAVAILABLE",
    "warning":                  "UNKNOWN",
    "zero_consumers_with_backlog": "CONSUMER_DEATH",
}


def _get_service_criticality_multiplier(
    service: str,
    signal_type: str,
    service_profile: dict | None,
) -> tuple[float, str]:
    if not service_profile:
        return 1.0, "no_profile"

    try:
        from src.graph.intelligence.service_criticality import (
            CATEGORY_TO_DEPENDENCY, CRITICALITY_MULTIPLIERS, NONE
        )
        failure_cat = _SIGNAL_TO_CATEGORY.get(signal_type, "")
        if not failure_cat:
            return 1.0, f"no_category_for:{signal_type}"

        dep = CATEGORY_TO_DEPENDENCY.get(failure_cat)
        if not dep:
            return 1.0, f"no_dep_for:{failure_cat}"

        deps = service_profile.get("critical_dependencies", {})
        dep_info = deps.get(dep, {})
        criticality = dep_info.get("criticality", NONE)
        multiplier = CRITICALITY_MULTIPLIERS.get(criticality, 1.0)
        reason = f"{dep}={criticality}:{dep_info.get('reason', '')[:60]}"
        return multiplier, reason
    except Exception:
        return 1.0, "profile_lookup_error"


def build_temporal_precursor_chain(
    events: list[IncidentEvent],
    t0: str,
    lookback_minutes: int = 30,
    service_profile: dict | None = None,
    bucket_seconds: int = 30,
) -> list[dict[str, Any]]:
    """
    Build precursor chain with P0, P1, P2 fixes:
    - P0: Cascade detection from dependency graph
    - P2: Logarithmic temporal weighting + pattern matching
    """
    from src.incidents.investigation_fixes import (
        detect_cascades, calculate_temporal_weight_logarithmic,
        match_known_patterns, detect_signal_conflicts
    )
    
    t0_dt = _parse_ts(t0)
    start = t0_dt - timedelta(minutes=lookback_minutes)
    window_seconds = lookback_minutes * 60
    end = t0_dt + timedelta(seconds=bucket_seconds)

    service_signal_weights: dict[str, float] = {}
    if service_profile:
        try:
            from src.graph.intelligence.service_profile_builder import get_service_signal_weights
            service_signal_weights = get_service_signal_weights(service_profile)
        except Exception:
            pass

    candidates = []
    first_service = None
    
    for event in events:
        dt = _parse_ts(event.timestamp)
        if not (start <= dt <= end):
            continue
        seconds_before = (t0_dt - dt).total_seconds()
        
        if first_service is None and seconds_before == 0:
            first_service = event.service

        llm_score = getattr(event, "_llm_score", 0.5)
        global_weight = _TEMPORAL_SIGNAL_WEIGHTS.get(event.signal_type) or llm_score
        service_weight = service_signal_weights.get(event.signal_type, global_weight)
        combined_weight = max(global_weight, service_weight)
        
        # P2: Logarithmic temporal weighting
        time_relevance = calculate_temporal_weight_logarithmic(seconds_before, window_seconds)
        
        svc_mult, svc_reason = _get_service_criticality_multiplier(
            event.service, event.signal_type, service_profile
        )
        precursor_score = round(combined_weight * svc_mult * time_relevance, 3)

        logger.info(
            f"[t0_score] service={event.service} signal={event.signal_type} "
            f"temporal={time_relevance:.3f} final={precursor_score:.3f}"
        )

        candidates.append({
            "timestamp":          event.timestamp,
            "service":            event.service,
            "signal_type":        event.signal_type,
            "severity":           event.severity,
            "message":            event.message[:300],
            "seconds_before_t0":  int(seconds_before),
            "precursor_score":    precursor_score,
            "global_weight":      global_weight,
            "service_weight":     service_weight,
            "service_multiplier": svc_mult,
            "temporal_mult":      round(time_relevance, 3),
            "service_profile_reason": svc_reason,
            "trace_id":           event.trace_id,
            "is_cascade":         False,
        })

    # P0: Detect cascades
    if first_service:
        cascades = detect_cascades(events, first_service, t0_dt)
        for cascade in cascades:
            cascade.update({
                "precursor_score": cascade.get("cascade_score", 0.8),
                "global_weight": 0.8,
                "is_cascade": True,
            })
            candidates.append(cascade)
            logger.info(f"[cascade] {cascade['service']} → {first_service}")

    # P1: Detect conflicts
    if first_service:
        conflicts = detect_signal_conflicts(events, first_service)
        if conflicts.get("conflict_detected"):
            logger.warning(f"[conflict] {first_service}: penalty={conflicts.get('penalty_reduction')}")

    seen: set[tuple[str, str]] = set()
    chain = []
    for item in sorted(candidates, key=lambda x: (x["timestamp"], -x.get("precursor_score", 0))):
        key = (item["service"], item["signal_type"])
        if key not in seen:
            seen.add(key)
            chain.append(item)

    # P2: Match known patterns
    pattern_match = match_known_patterns(chain)
    if pattern_match.get("matched"):
        logger.info(f"[pattern] {pattern_match['pattern_name']}, root={pattern_match['root_cause']}")

    return chain[:30]


def format_temporal_precursor_chain(chain: list[dict[str, Any]]) -> str:
    lines = ["## Temporal Precursor Chain", ""]
    if not chain:
        lines.append("No precursor chain detected.")
        return "\n".join(lines)
    for item in chain:
        minutes_before = round(item["seconds_before_t0"] / 60, 1)
        lines.append(
            f"- T0-{minutes_before}m {item['service']} "
            f"[{item['signal_type']}] score={item['precursor_score']} "
            f"{item['message']}"
        )
    return "\n".join(lines)


# =========================================================
# RANK SERVICES
# =========================================================

def rank_abnormal_services(
    events: list[IncidentEvent],
    t0: str,
    service_profile: dict | None = None,
) -> list[dict[str, Any]]:
    t0_dt = _parse_ts(t0)
    scores: dict[str, float] = defaultdict(float)
    first_seen: dict[str, str] = {}
    signal_types: dict[str, set[str]] = defaultdict(set)
    score_details: dict[str, list[dict]] = defaultdict(list)

    service_signal_weights: dict[str, float] = {}
    if service_profile:
        try:
            from src.graph.intelligence.service_profile_builder import get_service_signal_weights
            service_signal_weights = get_service_signal_weights(service_profile)
        except Exception:
            pass

    for event in events:
        delta = abs((_parse_ts(event.timestamp) - t0_dt).total_seconds())
        if delta > 180:
            continue
        service = event.service
        signal_types[service].add(event.signal_type)
        if service not in first_seen:
            first_seen[service] = event.timestamp

        time_score  = max(0.1, 1 - (delta / 180))
        llm_score   = getattr(event, "_llm_score", 0.5)
        global_w    = _SIGNAL_WEIGHTS.get(event.signal_type) or llm_score
        service_w   = service_signal_weights.get(event.signal_type, global_w)
        combined_w  = max(global_w, service_w)
        svc_mult, svc_reason = _get_service_criticality_multiplier(
            service, event.signal_type, service_profile
        )
        contribution = time_score * combined_w * svc_mult
        scores[service] += contribution

        score_details[service].append({
            "signal":             event.signal_type,
            "global_weight":      global_w,
            "service_weight":     service_w,
            "service_multiplier": svc_mult,
            "time_score":         round(time_score, 3),
            "contribution":       round(contribution, 4),
            "reason":             svc_reason,
        })

    ranked = sorted(
        [
            {
                "service":      svc,
                "score":        round(score, 3),
                "first_seen":   first_seen.get(svc),
                "signals":      sorted(signal_types[svc]),
                "score_details": score_details[svc][:5],
            }
            for svc, score in scores.items()
        ],
        key=lambda x: x["score"],
        reverse=True,
    )

    for r in ranked[:5]:
        logger.info(
            f"[root_ranker] candidate={r['service']} score={r['score']} "
            f"signals={r['signals']}"
        )

    return ranked


# =========================================================
# DETECTOR LOG
# =========================================================

_T0_DET_LOG_DIR = None


def _get_det_log_dir():
    from pathlib import Path
    global _T0_DET_LOG_DIR
    if _T0_DET_LOG_DIR is None:
        inv_dir = get_investigation_dir()
        if inv_dir:
            _T0_DET_LOG_DIR = Path(inv_dir) / "t0_detector"
        else:
            _T0_DET_LOG_DIR = Path("logs/t0_detector")
        _T0_DET_LOG_DIR.mkdir(parents=True, exist_ok=True)
    return _T0_DET_LOG_DIR


class _DetectorLog:
    """Lightweight per-call file logger for analyze_t0 internals."""

    def __init__(self, service: str, session_id: str = ""):
        import json
        from datetime import datetime, timezone
        self._json = json
        self._ts = lambda: datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self._service = service
        self._session_id = session_id
        _sid = session_id.split(":")[-1] if session_id else ""
        fname = f"{_sid}_det.log" if _sid else f"{service}_{ts}.log"
        self._path = _get_det_log_dir() / fname

    def close(self):
        try:
            from src.core.log_shipper import ship_and_index
            s3_key = ship_and_index(self._path, meta={"service": self._service})
            if s3_key and self._session_id:
                try:
                    from src.ui.session_store import SESSIONS_DIR, _INDEX_FILE
                    import json as _j
                    sid = self._session_id.split(":")[-1] if ":" in self._session_id else self._session_id
                    for user_dir in SESSIONS_DIR.iterdir():
                        if not user_dir.is_dir():
                            continue
                        idx_path = user_dir / _INDEX_FILE
                        if not idx_path.exists():
                            continue
                        entries = _j.loads(idx_path.read_text(encoding="utf-8"))
                        for e in entries:
                            if e.get("id") == sid:
                                e.setdefault("s3_logs", {})["t0_detector"] = s3_key
                                idx_path.write_text(_j.dumps(entries, default=str), encoding="utf-8")
                                break
                except Exception as e:
                    import logging as _lg
                    _lg.getLogger(__name__).warning(f"[log_shipper] session index update failed: {e}")
        except Exception as e:
            import logging as _lg
            _lg.getLogger(__name__).warning(f"[DetectorLog] session index update failed: {e}")

    def write(self, step: str, **kwargs):
        try:
            line = self._json.dumps({"ts": self._ts(), "step": step, **kwargs}, default=str)
            with self._path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


# =========================================================
# MAIN T0 ANALYSIS
# =========================================================


class _NullLog:
    """No-op logger for intermediate analyze_t0 probes that don't need logging."""
    def write(self, step: str, **kwargs): pass
    def close(self): pass

def analyze_t0(
    raw_events: list[dict[str, Any]],
    bucket_seconds: int = 30,
    service_profile: dict | None = None,
    session_id: str = "",
    no_log: bool = False,
    _investigation_id: str = "",
) -> dict[str, Any]:
    # Infer service name for log filename
    _svc = "unknown"
    for r in raw_events[:5]:
        s = r.get("service") or r.get("service_name") or ""
        if s and s != "unknown":
            _svc = s.split("-")[0] if "-" in s else s
            break
    _session_id = session_id
    dlog = _DetectorLog(_svc, session_id=_session_id) if not no_log else _NullLog()

    # Get investigation trace (fire-and-forget — won't break anything)
    _inv_trace = None
    if not no_log:
        try:
            from src.observability.investigation_trace import get_trace
            _inv_trace = get_trace({"investigation_id": _investigation_id or session_id or _svc})
        except Exception:
            pass

    # Step 1: normalize
    events = sorted(
        [normalize_event(r) for r in raw_events],
        key=lambda e: _parse_ts(e.timestamp),
    )
    dlog.write("normalize", total_raw=len(raw_events), normalized=len(events),
               services=list({e.service for e in events}),
               pre_llm_signals={s: sum(1 for e in events if e.signal_type == s)
                                 for s in {e.signal_type for e in events}})

    # Trace: normalization
    if _inv_trace:
        try:
            _pre_signals = {}
            for e in events:
                _pre_signals[e.signal_type] = _pre_signals.get(e.signal_type, 0) + 1
            _inv_trace.section("T0: NORMALIZATION (pre-LLM)", data={
                "Raw events input": len(raw_events),
                "Normalized events": len(events),
                "Unique services": list({e.service for e in events}),
                "Pre-LLM signal distribution": _pre_signals,
                "Events needing LLM": sum(1 for e in events if e.signal_type in ("unknown", "error", "warning")),
                "Events keyword-classified": sum(1 for e in events if e.signal_type not in ("unknown", "error", "warning")),
            })
        except Exception:
            pass

    # Step 2: batch LLM classify
    _batch_classify_events(events)
    dlog.write("llm_classify",
               post_llm_signals={s: sum(1 for e in events if e.signal_type == s)
                                  for s in {e.signal_type for e in events}},
               sample=[{"svc": e.service, "sig": e.signal_type,
                         "score": getattr(e, "_llm_score", None),
                         "msg": e.message[:80]}
                        for e in events[:10]])

    # Trace: LLM classification result
    if _inv_trace:
        try:
            _post_signals = {}
            for e in events:
                _post_signals[e.signal_type] = _post_signals.get(e.signal_type, 0) + 1
            _per_svc = {}
            for e in events:
                _per_svc[e.service] = _per_svc.get(e.service, 0) + 1
            _inv_trace.section("T0: LLM SIGNAL CLASSIFICATION", data={
                "Post-LLM signal distribution": dict(sorted(_post_signals.items(), key=lambda x: -x[1])),
                "Per-service event counts": dict(sorted(_per_svc.items(), key=lambda x: -x[1])),
                "Total events classified": len(events),
                "Sample LLM results (first 10)": [
                    {"service": e.service, "signal": e.signal_type,
                     "llm_score": round(getattr(e, "_llm_score", 0.5), 2),
                     "severity": e.severity, "msg": e.message[:80]}
                    for e in events[:10]
                ],
            })
        except Exception:
            pass

    # Step 3: 30s buckets
    buckets = bucket_events(events, bucket_seconds=bucket_seconds)
    dlog.write("bucket_30s", total_buckets=len(buckets),
               non_empty=sum(1 for b in buckets if b.total_events > 0),
               top_buckets=[{"start": b.bucket_start, "events": b.total_events,
                              "services": b.service_counts, "signals": b.signal_counts}
                             for b in sorted(buckets, key=lambda x: x.total_events, reverse=True)[:5]])

    # Trace: bucketing
    if _inv_trace:
        try:
            _non_empty = [b for b in buckets if b.total_events > 0]
            _inv_trace.section("T0: TIME BUCKETING (30s)", data={
                "Bucket size": f"{bucket_seconds} seconds",
                "Total buckets": len(buckets),
                "Non-empty buckets": len(_non_empty),
                "Top 10 buckets by event count": [
                    {"time": b.bucket_start, "events": b.total_events,
                     "services": b.service_counts, "signals": b.signal_counts}
                    for b in sorted(_non_empty, key=lambda x: x.total_events, reverse=True)[:10]
                ],
            })
        except Exception:
            pass

    # Step 3a: Per-service bucketing — detect subtle spikes in quiet components
    per_service_bucket = detect_t0_bucket_per_service(
        events, bucket_seconds=bucket_seconds, min_events=2,
    )
    dlog.write("t0_per_service",
               found=per_service_bucket is not None,
               t0=per_service_bucket.bucket_start if per_service_bucket else None,
               service_counts=per_service_bucket.service_counts if per_service_bucket else None)

    # Step 3b: Combined bucketing (existing approach)
    t0_bucket = detect_t0_bucket(buckets, min_events=3, events=events, _inv_trace=_inv_trace)
    dlog.write("t0_detect_30s",
               found=t0_bucket is not None,
               t0=t0_bucket.bucket_start if t0_bucket else None,
               bucket_events=t0_bucket.total_events if t0_bucket else None,
               service_counts=t0_bucket.service_counts if t0_bucket else None,
               signal_counts=t0_bucket.signal_counts if t0_bucket else None)

    # Trace: spike detection
    if _inv_trace:
        try:
            _inv_trace.section("T0: SPIKE DETECTION (ensemble)", data={
                "Per-service spike found": per_service_bucket is not None,
                "Per-service spike time": per_service_bucket.bucket_start if per_service_bucket else "(none)",
                "Per-service spike services": per_service_bucket.service_counts if per_service_bucket else {},
                "Combined spike found": t0_bucket is not None,
                "Combined spike time": t0_bucket.bucket_start if t0_bucket else "(none)",
                "Combined spike events": t0_bucket.total_events if t0_bucket else 0,
                "Combined spike services": t0_bucket.service_counts if t0_bucket else {},
                "Combined spike signals": t0_bucket.signal_counts if t0_bucket else {},
            })
        except Exception:
            pass

    # Merge: pick the EARLIEST spike between per-service and combined
    if per_service_bucket and t0_bucket:
        ps_dt = _parse_ts(per_service_bucket.bucket_start)
        combined_dt = _parse_ts(t0_bucket.bucket_start)
        if ps_dt <= combined_dt:
            t0_bucket = per_service_bucket
            logger.info(
                f"[t0] per-service spike is earlier ({per_service_bucket.bucket_start}) "
                f"than combined ({t0_bucket.bucket_start}) — using per-service result"
            )
    elif per_service_bucket and not t0_bucket:
        t0_bucket = per_service_bucket
        logger.info(
            f"[t0] combined detection missed spike — per-service found it at "
            f"{per_service_bucket.bucket_start}"
        )

    if not t0_bucket:
        # Fallback: 60s buckets, lower threshold — catches sparse retry storms
        buckets_60 = bucket_events(events, bucket_seconds=60)
        t0_bucket = detect_t0_bucket(buckets_60, min_events=2, events=events, _inv_trace=_inv_trace)
        if t0_bucket:
            buckets = buckets_60
            logger.info(f"[t0] sparse signal — switched to 60s buckets, T0={t0_bucket.bucket_start}")
        dlog.write("t0_detect_60s_fallback",
                   found=t0_bucket is not None,
                   t0=t0_bucket.bucket_start if t0_bucket else None,
                   total_60s_buckets=len(buckets_60))

    if not t0_bucket:
        dlog.write("result", t0=None, reason="No abnormal spike detected")
        dlog.close()
        return asdict(T0Result(
            t0=None,
            first_abnormal_service=None,
            first_abnormal_signal=None,
            confidence=0.0,
            reason="No abnormal spike detected.",
            focused_windows={},
            precursor_events=[],
            buckets=[asdict(b) for b in buckets],
            ranked_services=[],
            temporal_precursor_chain=[],
        ))

    t0 = t0_bucket.bucket_start
    first_service = max(t0_bucket.service_counts.items(), key=lambda x: x[1])[0] if t0_bucket.service_counts else None

    # Pick first_signal by highest LLM severity_score in the T0 bucket.
    # LLM already scored each event 0.0-1.0 — use max score signal, not most frequent.
    # Falls back to most-frequent if no LLM scores available.
    if t0_bucket.signal_counts:
        # Build max LLM score per signal type from events in this bucket
        t0_dt = _parse_ts(t0)
        t0_end = t0_dt + timedelta(seconds=bucket_seconds)
        bucket_signal_scores: dict[str, float] = {}
        for ev in events:
            try:
                ev_dt = _parse_ts(ev.timestamp)
                if t0_dt <= ev_dt < t0_end:
                    sig = ev.signal_type
                    score = getattr(ev, "_llm_score", 0.0)
                    bucket_signal_scores[sig] = max(bucket_signal_scores.get(sig, 0.0), score)
            except Exception:
                pass

        if bucket_signal_scores:
            # Highest LLM score wins; tiebreak by signal_priority then count
            first_signal = max(
                bucket_signal_scores.keys(),
                key=lambda s: (
                    bucket_signal_scores[s],
                    -_SIGNAL_PRIORITY.get(s, 999),
                    t0_bucket.signal_counts.get(s, 0),
                )
            )
        else:
            first_signal = max(t0_bucket.signal_counts.items(), key=lambda x: x[1])[0]
    else:
        first_signal = None

    precursors = extract_precursors(events, t0)
    dlog.write("precursors", count=len(precursors),
               events=[{"ts": p["timestamp"][:19], "svc": p["service"],
                         "sig": p["signal_type"], "msg": p["message"][:100]}
                        for p in precursors[:10]])

    precursor_chain = build_temporal_precursor_chain(
        events=events, t0=t0, lookback_minutes=30,
        service_profile=service_profile,
        bucket_seconds=bucket_seconds,
    )
    dlog.write("precursor_chain", count=len(precursor_chain),
               chain=[{"ts": c["timestamp"][:19], "svc": c["service"],
                        "sig": c["signal_type"], "score": c["precursor_score"],
                        "secs_before": c["seconds_before_t0"]}
                       for c in precursor_chain[:15]])

    ranked_services = rank_abnormal_services(events, t0, service_profile=service_profile)
    dlog.write("ranked_services",
               candidates=[{"svc": r["service"], "score": r["score"],
                             "signals": r["signals"], "first_seen": r["first_seen"]}
                            for r in ranked_services[:10]])

    # Trace: precursors, chain, and ranked services
    if _inv_trace:
        try:
            _inv_trace.section("T0: PRECURSOR EVENTS & CHAIN", data={
                "Precursor events (before T0)": len(precursors),
                "Precursor chain (scored)": len(precursor_chain),
                "Chain detail": [
                    {"ts": c["timestamp"][:19], "service": c["service"],
                     "signal": c["signal_type"], "score": round(c["precursor_score"], 3),
                     "seconds_before_t0": c["seconds_before_t0"],
                     "global_weight": c.get("global_weight", 0),
                     "dep_multiplier": c.get("service_multiplier", 1.0)}
                    for c in precursor_chain[:15]
                ],
                "Ranked services": [
                    {"service": r["service"], "score": round(r["score"], 3),
                     "signals": r["signals"], "first_seen": r.get("first_seen", "")}
                    for r in ranked_services[:10]
                ],
            })
        except Exception:
            pass

    _base      = get_metric_threshold("t0_confidence_base",    0.65)
    _precursor = get_metric_threshold("t0_confidence_precursor", 0.10)
    _ranked    = get_metric_threshold("t0_confidence_ranked",   0.10)
    _strong    = get_metric_threshold("t0_confidence_strong_signal", 0.10)

    # Strong signal: use LLM score of the best event in T0 bucket instead of hardcoded list
    best_bucket_score = max(bucket_signal_scores.values()) if bucket_signal_scores else 0.0

    confidence = _base
    if precursors:                   confidence += _precursor
    if ranked_services:              confidence += _ranked
    if best_bucket_score >= 0.65:    confidence += _strong
    confidence = round(min(confidence, 0.95), 2)

    dlog.write("result", t0=t0, first_service=first_service, first_signal=first_signal,
               confidence=confidence, precursor_count=len(precursors),
               ranked_count=len(ranked_services))

    # Trace: confidence calculation and final T0 result
    if _inv_trace:
        try:
            _inv_trace.section("T0: CONFIDENCE CALCULATION", data={
                "Base confidence": _base,
                "+precursor bonus": _precursor if precursors else 0,
                "+ranked bonus": _ranked if ranked_services else 0,
                "+strong signal bonus": _strong if best_bucket_score >= 0.65 else 0,
                "Best LLM score in spike bucket": round(best_bucket_score, 3),
                "Final confidence": confidence,
                "T0 timestamp": t0,
                "First abnormal service": first_service,
                "First abnormal signal": first_signal,
                "Signal scores in spike bucket": {k: round(v, 3) for k, v in sorted(bucket_signal_scores.items(), key=lambda x: -x[1])[:10]} if bucket_signal_scores else {},
            })
        except Exception:
            pass

    dlog.close()
    return asdict(T0Result(
        t0=t0,
        first_abnormal_service=first_service,
        first_abnormal_signal=first_signal,
        confidence=confidence,
        reason=(
            f"First abnormal bucket detected at {t0}. "
            f"Top service={first_service}, top signal={first_signal}."
        ),
        focused_windows=build_focused_windows(t0),
        precursor_events=precursors,
        buckets=[asdict(b) for b in buckets],
        ranked_services=ranked_services,
        temporal_precursor_chain=precursor_chain,
    ))


# =========================================================
# FORMATTER
# =========================================================

def format_t0_analysis(
    raw_events: list[dict[str, Any]],
    service_profile: dict | None = None,
) -> str:
    result = analyze_t0(raw_events, service_profile=service_profile)
    lines = ["# T0 Incident Analysis", ""]

    if not result["t0"]:
        lines += ["No T0 detected.", "", result["reason"]]
        return "\n".join(lines)

    lines += [
        f"- T0: {result['t0']}",
        f"- First abnormal service: {result['first_abnormal_service']}",
        f"- First abnormal signal: {result['first_abnormal_signal']}",
        f"- Confidence: {result['confidence']}",
        "",
        result["reason"],
        "",
        "## Focused Windows",
        "",
    ]
    for name, window in result["focused_windows"].items():
        lines.append(f"- {name}: {window['start']} → {window['end']}")

    lines += ["", "## Ranked Root-Cause Candidate Services", ""]
    for item in result["ranked_services"][:10]:
        lines.append(
            f"- {item['service']} score={item['score']} "
            f"first_seen={item['first_seen']} signals={', '.join(item['signals'])}"
        )

    lines += ["", "## Precursor Events", ""]
    for event in result["precursor_events"][:15]:
        lines.append(
            f"- {event['timestamp']} {event['service']} "
            f"[{event['signal_type']}] {event['message']}"
        )

    chain = result.get("temporal_precursor_chain", [])
    if chain:
        lines += ["", format_temporal_precursor_chain(chain)]

    return "\n".join(lines)
