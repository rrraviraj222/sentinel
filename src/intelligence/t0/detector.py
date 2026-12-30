"""
T0 / Root-Cause Candidate Detector
=====================================
Input:  ranked_evidence  (from ranker.py)
        timeline         (from builder.py)
        agent_findings   (list of AgentFinding dicts)

Output:
{
    "t0_timestamp":        str | None,
    "t0_service":          str | None,
    "t0_signal":           str | None,
    "reason":              str,
    "confidence":          "low" | "medium" | "high",
    "supporting_evidence": list[dict],
}

Logic (Tiered Classification):
1. Tier 1 — Hard deterministic rules: OOMKilled, exit code 137/139,
   CrashLoopBackOff, fatal exceptions → always root_cause.
   Health checks, routine DNS → always noise.
2. Tier 2 — Contextual rules: deployment within incident window,
   high-severity ensemble anomaly → root_cause.
   Error rate spikes correlating with known root_cause → symptom.
3. Tier 3 — LLM classification: only for remaining ambiguous signals,
   with context about what was already classified.
4. Merge all tiers, rules override LLM on conflict.
5. Pick earliest high-confidence root signal, boost when sources agree.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pydantic import BaseModel, Field
from typing import Literal


# ── Pydantic schema for batch LLM classification ──────────────────────────────

class _CandidateItem(BaseModel):
    index: int
    role: Literal["root_cause", "symptom", "noise", "unknown"]
    priority: int = Field(ge=1, le=10, description="1=strongest root-cause, 10=weakest")
    corroboration_score: float = Field(ge=0.0, le=1.0, description="How strongly this item corroborates the overall failure pattern")


class _CandidateBatch(BaseModel):
    items: list[_CandidateItem]


# ── Tiered Deterministic Classification ───────────────────────────────────────
# Classifies based on STRUCTURED FIELDS (signal_type, severity, agent) that
# upstream agents already assigned. Text regex only as safety net for
# signal_type="unknown" items.

# Tier 1: signal_type → role mapping (agents already classified these)
_SIGNAL_TYPE_RULES: dict[str, tuple[str, int, float]] = {
    # signal_type: (role, priority, corroboration_score)
    "oom":        ("root_cause", 1, 0.95),
    "restart":    ("root_cause", 2, 0.85),
    "deployment": ("root_cause", 3, 0.80),
    "config":     ("root_cause", 3, 0.80),
    "dependency": ("root_cause", 4, 0.70),
}

# Tier 2: For signal_type="unknown" or "error_log", check text for definitive signals
_TEXT_ROOT_CAUSE: list[tuple[re.Pattern, int]] = [
    (re.compile(r"exit.?code.?137|oomkilled|out.?of.?memory", re.I), 1),
    (re.compile(r"exit.?code.?139|segfault|sigsegv", re.I), 2),
    (re.compile(r"crashloopbackoff", re.I), 2),
    (re.compile(r"connection.?refused|econnrefused", re.I), 2),
    (re.compile(r"no.?space.?left|disk.?full", re.I), 2),
]

_TEXT_NOISE: re.Pattern = re.compile(
    r"(health.?check|readiness.?probe|liveness.?probe).*(200|ok|success)"
    r"|dns.?resolution.*(completed|success)"
    r"|successfully.?assigned"
    r"|pulled.?image.*success",
    re.I,
)

_TEXT_SYMPTOM: re.Pattern = re.compile(
    r"\b50[234]\b.*(unavailable|bad.?gateway|timeout)"
    r"|deadline.?exceeded|upstream.?timeout"
    r"|grpc.*unavailable",
    re.I,
)


def _deterministic_classify(ranked_evidence: list[dict]) -> dict[int, _CandidateItem]:
    """
    Tiered classification using structured fields first, text fallback second.
    Returns index → _CandidateItem for confidently classified items.
    """
    classified: dict[int, _CandidateItem] = {}

    for i, ev in enumerate(ranked_evidence[:40]):
        signal_type = (ev.get("signal_type") or ev.get("signal") or "").lower()
        severity = (ev.get("severity") or "").lower()

        # ── Tier 1: Structured field match ──
        if signal_type in _SIGNAL_TYPE_RULES:
            role, priority, corr = _SIGNAL_TYPE_RULES[signal_type]
            classified[i] = _CandidateItem(
                index=i, role=role, priority=priority,
                corroboration_score=corr,
            )
            continue

        # Latency with critical/error severity = symptom (effect, not cause)
        if signal_type == "latency":
            classified[i] = _CandidateItem(
                index=i, role="symptom", priority=8,
                corroboration_score=0.3,
            )
            continue

        # ── Tier 2: Text safety net (only for unknown/error_log) ──
        text = _evidence_text(ev)

        for pattern, priority in _TEXT_ROOT_CAUSE:
            if pattern.search(text):
                classified[i] = _CandidateItem(
                    index=i, role="root_cause", priority=priority,
                    corroboration_score=0.9,
                )
                break
        if i in classified:
            continue

        if _TEXT_NOISE.search(text):
            classified[i] = _CandidateItem(
                index=i, role="noise", priority=10,
                corroboration_score=0.0,
            )
            continue

        if _TEXT_SYMPTOM.search(text):
            classified[i] = _CandidateItem(
                index=i, role="symptom", priority=8,
                corroboration_score=0.2,
            )
            continue

        # info severity + unknown signal_type = likely noise
        if signal_type == "unknown" and severity == "info":
            classified[i] = _CandidateItem(
                index=i, role="noise", priority=10,
                corroboration_score=0.0,
            )

    return classified


def _evidence_text(ev: dict) -> str:
    """Combine text fields for safety-net pattern matching."""
    return " ".join(filter(None, [
        ev.get("summary"),
        ev.get("issue"),
        ev.get("suspected_root_cause"),
    ]))


_CLASSIFY_PROMPT = """You are an SRE root-cause analysis engine classifying evidence from a production incident.

IMPORTANT CONTEXT — These signals have ALREADY been classified with high confidence by deterministic rules:
{already_classified}

Your job: classify ONLY the remaining ambiguous signals below, considering the above context.

For each item return:
- index: same index as input
- role:
  - root_cause: this signal represents the initiating failure — it preceded and caused other failures.
    It is a change in system state (resource exhausted, process died, entity missing, config broken)
    not a consequence of one. If removed, the incident would not have occurred.
  - symptom: this signal is a downstream observable effect of a root cause.
    It describes degraded behaviour (errors, slowness, unavailability) experienced by callers.
    Removing it would not prevent the incident.
  - noise: this signal is unrelated to the incident, describes normal/healthy operation,
    or is a monitoring artefact with no causal connection to the failure.
- priority: integer 1-10 representing root-cause signal strength.
  Assign based on causal distance from the origin of failure:
  1-3 = direct initiating failure (resource exhaustion, process termination, data corruption, missing dependency)
  4-6 = amplifying failure (retry loops, backpressure, consumer disconnection triggered by the above)
  7-9 = downstream degradation (latency, error rates, queue growth as a result)
  10  = symptom or noise (should not be selected as T0)
  Symptoms and noise must always receive priority >= 8.
- corroboration_score: 0.0-1.0.
  How independently verifiable is this signal as a root cause.
  High (0.8-1.0): signal comes from a different observability source than other root-cause items
  and points to the same service/failure at the same time — multi-source agreement.
  Medium (0.4-0.7): signal is consistent with other evidence but from the same source or indirect.
  Low (0.0-0.3): signal is isolated, ambiguous, or only weakly connected to the failure.

Evidence items to classify:
{items}"""


# ── Signal causal classification (loaded from config) ─────────────────────────
# These are derived from incident_config.py which reads config/incident_config.json.
# Users can add/remove signals via the Signal Config UI or by editing the JSON directly.

from src.incidents.incident_config import (
    get_root_cause_signals,
    get_symptom_signals,
)


def _get_cause_signals() -> set[str]:
    """Root-cause / initiating failure signals — loaded from config."""
    return get_root_cause_signals()


def _get_effect_signals() -> set[str]:
    """Symptom / downstream-effect signals — loaded from config."""
    return get_symptom_signals()


def _get_metric_to_signal_map() -> dict[str, str]:
    """Metric name → signal type mapping for change-point detection.
    Reads from incident_config.json 'metric_signal_map' section,
    falling back to sensible defaults."""
    from src.incidents.incident_config import _load
    custom = _load().get("metric_signal_map", {})
    defaults = {
        "memory": "memory_leak",
        "cpu": "cpu_spike",
        "latency": "latency_degradation",
        "error_rate": "error_rate_spike",
        "restarts": "restart",
    }
    return {**defaults, **custom}


# ── Improvement 1: Metric Change-Point T0 ─────────────────────────────────────

def _detect_metric_change_points(
    structured_metrics: dict,
    incident_window: dict | None = None,
) -> list[dict]:
    """
    Run CUSUM change-point detection on each metric timeseries.
    Returns list of candidate T0 signals from metric anomalies.
    """
    from src.incidents.cusum_detector import detect_change_point

    candidates = []
    metric_signal_map = _get_metric_to_signal_map()

    for metric_name, metric_data in (structured_metrics or {}).items():
        if not isinstance(metric_data, dict):
            continue
        datapoints = metric_data.get("datapoints") or []
        if len(datapoints) < 5:
            continue

        values = [dp.get("value", 0) for dp in datapoints if isinstance(dp, dict)]
        timestamps = [dp.get("timestamp", "") for dp in datapoints if isinstance(dp, dict)]

        if not values or not timestamps:
            continue

        change_idx = detect_change_point(values)
        if change_idx is not None and change_idx < len(timestamps):
            signal_type = metric_signal_map.get(metric_name, "unknown")

            pre_mean = sum(values[:change_idx]) / max(1, change_idx)
            post_mean = sum(values[change_idx:]) / max(1, len(values) - change_idx)
            magnitude = abs(post_mean - pre_mean) / max(1, pre_mean)

            candidates.append({
                "timestamp": timestamps[change_idx],
                "service": metric_data.get("service", ""),
                "signal_type": signal_type,
                "summary": (
                    f"{metric_name} change-point detected: "
                    f"shifted from avg {pre_mean:.1f} to {post_mean:.1f} "
                    f"({magnitude:.0%} change)"
                ),
                "confidence": min(0.85, 0.4 + magnitude),
                "method": "cusum_change_point",
                "source": "metrics",
                "evidence_role": "root_cause",
            })

    return candidates


# ── Improvement 3: Temporal Clustering ─────────────────────────────────────────

def _temporal_cluster_candidates(
    ranked_evidence: list[dict],
    window_minutes: int = 5,
) -> list[dict]:
    """
    Group evidence into time windows and find the earliest window with
    signals from multiple independent sources.
    """
    timed_evidence = []
    for ev in ranked_evidence:
        ts_str = ev.get("timestamp")
        if not ts_str:
            continue
        try:
            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            timed_evidence.append((ts, ev))
        except Exception:
            continue

    if len(timed_evidence) < 2:
        return []

    timed_evidence.sort(key=lambda x: x[0])

    best_window_start = None
    best_window_sources: set = set()
    best_window_items: list = []

    for i, (ts_i, ev_i) in enumerate(timed_evidence):
        window_end = ts_i + timedelta(minutes=window_minutes)

        sources_in_window: set = set()
        items_in_window: list = []

        for ts_j, ev_j in timed_evidence[i:]:
            if ts_j > window_end:
                break
            source = ev_j.get("agent") or ev_j.get("source") or ""
            if source:
                sources_in_window.add(source)
            items_in_window.append(ev_j)

        if len(sources_in_window) >= 2:
            if best_window_start is None:
                best_window_start = ts_i
                best_window_sources = sources_in_window
                best_window_items = items_in_window
            break

    if not best_window_items:
        return []

    earliest = best_window_items[0]
    boost = {
        **earliest,
        "_cluster_boost": 0.3,
        "_cluster_sources": list(best_window_sources),
        "_cluster_size": len(best_window_items),
        "_cluster_method": "temporal_clustering",
    }

    return [boost]


# ── Improvement 5: Deployment Proximity Scoring ───────────────────────────────

def _boost_deployment_proximity(
    ranked_evidence: list[dict],
    classified_map: dict,
) -> dict:
    """
    For each deployment/config signal, calculate time delta to the first
    error/restart/oom signal. Boost the deployment's priority if close.
    """
    deployments = []
    errors = []

    for i, ev in enumerate(ranked_evidence):
        ts_str = ev.get("timestamp")
        if not ts_str:
            continue
        try:
            ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        except Exception:
            continue

        sig = (ev.get("signal_type") or ev.get("signal") or "").lower()
        if sig in ("deployment", "config"):
            deployments.append((i, ts, ev))
        elif sig in ("oom", "restart", "error_log"):
            errors.append((i, ts, ev))

    if not deployments or not errors:
        return classified_map

    updated = dict(classified_map)

    for dep_idx, dep_ts, dep_ev in deployments:
        errors_after = [(i, ts, ev) for i, ts, ev in errors if ts > dep_ts]
        if not errors_after:
            continue

        first_error_ts = min(ts for _, ts, _ in errors_after)
        delta_minutes = (first_error_ts - dep_ts).total_seconds() / 60

        if delta_minutes < 5:
            priority_boost = 3
        elif delta_minutes < 30:
            priority_boost = 2
        elif delta_minutes < 120:
            priority_boost = 1
        else:
            priority_boost = 0

        if priority_boost > 0 and dep_idx in updated:
            old_item = updated[dep_idx]
            new_priority = max(1, old_item.priority - priority_boost)
            updated[dep_idx] = _CandidateItem(
                index=dep_idx,
                role="root_cause",
                priority=new_priority,
                corroboration_score=min(0.9, old_item.corroboration_score + 0.2),
            )

    return updated


# ── Improvement 6: Negative Evidence Rules ────────────────────────────────────

def _apply_negative_evidence(
    ranked_evidence: list[dict],
    classified_map: dict,
    agent_findings: list[dict],
) -> tuple[dict, list[str]]:
    """
    Check what signal types are ABSENT and adjust classifications accordingly.
    """
    signal_types_present = {
        (ev.get("signal_type") or ev.get("signal") or "unknown").lower()
        for ev in ranked_evidence
    }
    infra_signals = {"oom", "restart", "latency"}
    code_signals = {"deployment", "config"}

    has_infra = bool(signal_types_present & infra_signals)
    has_code = bool(signal_types_present & code_signals)
    has_errors = "error_log" in signal_types_present

    updated = dict(classified_map)
    notes: list[str] = []

    # Rule 1: No infrastructure signals + errors present → boost dependency/deployment
    if not has_infra and has_errors:
        notes.append(
            "No infrastructure signals (OOM, restart, latency) detected. "
            "Error is likely from code change or dependency failure."
        )
        for i, item in updated.items():
            if i < len(ranked_evidence):
                sig = (ranked_evidence[i].get("signal_type") or "").lower()
                if sig in ("dependency", "deployment", "config"):
                    updated[i] = _CandidateItem(
                        index=i,
                        role="root_cause",
                        priority=max(1, item.priority - 1),
                        corroboration_score=min(1.0, item.corroboration_score + 0.15),
                    )

    # Rule 2: No recent deployments + new errors → boost dependency
    if not has_code and has_errors:
        notes.append(
            "No recent deployment or config changes detected. "
            "Error likely originates from external dependency or data issue."
        )
        for i, item in updated.items():
            if i < len(ranked_evidence):
                sig = (ranked_evidence[i].get("signal_type") or "").lower()
                if sig == "dependency":
                    updated[i] = _CandidateItem(
                        index=i,
                        role="root_cause",
                        priority=max(1, item.priority - 1),
                        corroboration_score=min(1.0, item.corroboration_score + 0.1),
                    )

    # Rule 3: All agents report healthy + user reports issue → likely transient
    all_healthy = all(
        f.get("confidence") == "low"
        and (f.get("suspected_root_cause") or "").lower() in ("", "unknown", "none")
        for f in agent_findings
        if isinstance(f, dict)
    )
    if all_healthy and agent_findings:
        notes.append(
            "All agents report healthy state. Issue may be transient, "
            "already resolved, or outside the investigated time window."
        )

    return updated, notes


# ── Improvement 7: Trace-Derived T0 ──────────────────────────────────────────

def _detect_trace_t0(
    trace_data: list[dict],
    enriched_trace: dict | None = None,
) -> dict | None:
    """
    Extract T0 from distributed trace spans.
    Finds the FIRST span with an error status for ms-precision T0.
    """
    # Try enriched_trace first (richer, already parsed)
    if enriched_trace and enriched_trace.get("success"):
        findings = enriched_trace.get("findings") or {}
        errors = findings.get("errors") or []
        if errors:
            first_error = errors[0]
            return {
                "timestamp":    first_error.get("timestamp") or first_error.get("start_time", ""),
                "service":      first_error.get("service") or first_error.get("trace_service", ""),
                "signal_type":  "trace_error",
                "summary":      (
                    f"Trace span error: {first_error.get('operation', '')} "
                    f"status={first_error.get('status_code', 'ERROR')} "
                    f"in {first_error.get('service', '')}"
                )[:200],
                "confidence":   0.90,
                "method":       "trace_span_error",
                "source":       "gcp",
                "evidence_role": "root_cause",
            }

    # Fallback: parse raw trace_data spans
    if not trace_data:
        return None

    error_spans = [
        span for span in trace_data
        if isinstance(span, dict)
        and (span.get("status", "").lower() in ("error", "fail", "failed")
             or str(span.get("status_code", "")).startswith(("4", "5")))
    ]

    if not error_spans:
        return None

    error_spans.sort(key=lambda s: s.get("start_time") or s.get("timestamp") or "9999")
    first = error_spans[0]

    return {
        "timestamp":    first.get("start_time") or first.get("timestamp", ""),
        "service":      first.get("service", ""),
        "signal_type":  "trace_error",
        "summary":      (
            f"First failing span: {first.get('operation', first.get('name', ''))} "
            f"in {first.get('service', '')} "
            f"(duration={first.get('duration_ms', '?')}ms, "
            f"status={first.get('status', first.get('status_code', '?'))})"
        )[:200],
        "confidence":   0.90,
        "method":       "trace_span_error",
        "source":       "gcp",
        "evidence_role": "root_cause",
    }


# ── Improvement 8: Causal Ordering ───────────────────────────────────────────

def _pick_best_with_causal_ordering(
    candidates: list[dict],
    merged_map: dict[int, _CandidateItem] | None = None,
    window_seconds: int = 120,
    cause_signals: set[str] | None = None,
    effect_signals: set[str] | None = None,
) -> dict:
    """
    Pick the best T0 candidate with causal ordering applied.
    When an EFFECT signal is earliest but a CAUSE signal exists within
    the time window, prefer the CAUSE.
    """
    if cause_signals is None:
        cause_signals = _get_cause_signals()
    if effect_signals is None:
        effect_signals = _get_effect_signals()

    if not candidates:
        return {}

    best = candidates[0]
    best_signal = (best.get("signal_type") or best.get("signal") or "unknown").lower()
    best_ts = best.get("timestamp") or ""

    if best_signal in cause_signals:
        return best

    if best_signal in effect_signals and best_ts:
        for candidate in candidates[1:]:
            cand_signal = (candidate.get("signal_type") or candidate.get("signal") or "").lower()
            cand_ts = candidate.get("timestamp") or ""

            if cand_signal not in cause_signals:
                continue
            if not cand_ts:
                continue

            if _within_minutes(best_ts, cand_ts, window_seconds / 60):
                return candidate

    return best


# ── Improvement 9: Recurrence Detection ──────────────────────────────────────

# Simple cache: (service, frozenset(signals)) → (result_dict, expiry_time)
_recurrence_cache: dict[tuple, tuple[dict, float]] = {}
_RECURRENCE_CACHE_TTL = 300  # 5 minutes


def _check_recurrence(
    service: str,
    signal_types_present: set[str],
    incident_memory_path: str = "artifacts/incident_memory/incidents.jsonl",
) -> dict:
    """
    Check if this service has had similar incidents recently.
    Returns recurrence info with confidence boost.
    Results are cached for 5 minutes to avoid re-reading disk on every call.
    """
    import json as _json
    import time as _time
    from pathlib import Path

    cache_key = (service, frozenset(signal_types_present), incident_memory_path)
    cached = _recurrence_cache.get(cache_key)
    if cached:
        result, expiry = cached
        if _time.time() < expiry:
            return result

    result: dict = {"has_match": False, "match_count": 0, "confidence_boost": 0.0}

    mem_path = Path(incident_memory_path)
    if not mem_path.exists():
        _recurrence_cache[cache_key] = (result, _time.time() + _RECURRENCE_CACHE_TTL)
        return result

    cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    recent_incidents: list = []

    try:
        for line in mem_path.read_text(encoding="utf-8").strip().split("\n"):
            if not line.strip():
                continue
            incident = _json.loads(line)
            ts = incident.get("timestamp", "")
            try:
                incident_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if incident_dt > cutoff:
                    recent_incidents.append(incident)
            except Exception:
                continue
    except Exception:
        _recurrence_cache[cache_key] = (result, _time.time() + _RECURRENCE_CACHE_TTL)
        return result

    matches = []
    for incident in recent_incidents:
        inc_service = incident.get("service", "")
        if inc_service != service:
            continue

        inc_root = incident.get("root_cause", {})
        inc_signal = (inc_root.get("signal_type") or inc_root.get("t0_signal") or "").lower()

        if inc_signal and inc_signal in signal_types_present:
            matches.append({
                "signal": inc_signal,
                "cause": (inc_root.get("description") or inc_root.get("summary", ""))[:100],
                "timestamp": incident.get("timestamp", ""),
            })

    if not matches:
        _recurrence_cache[cache_key] = (result, _time.time() + _RECURRENCE_CACHE_TTL)
        return result

    match_count = len(matches)
    if match_count >= 3:
        boost = 0.25
    elif match_count >= 2:
        boost = 0.20
    else:
        boost = 0.10

    most_common_signal = max(
        set(m["signal"] for m in matches),
        key=lambda s: sum(1 for m in matches if m["signal"] == s),
    )
    latest_match = max(matches, key=lambda m: m["timestamp"])

    final_result = {
        "has_match":        True,
        "match_count":      match_count,
        "matched_signal":   most_common_signal,
        "matched_cause":    latest_match["cause"],
        "confidence_boost": boost,
        "note": (
            f"Recurring pattern: {service} has had {match_count} similar "
            f"{most_common_signal.upper()} incident(s) in the last 30 days. "
            f"Last occurrence: {latest_match['timestamp'][:10]}. "
            f"Previous root cause: {latest_match['cause']}"
        ),
    }
    _recurrence_cache[cache_key] = (final_result, _time.time() + _RECURRENCE_CACHE_TTL)
    return final_result


# ── Improvement 10: Multi-Component T0 ───────────────────────────────────────

def _per_component_t0(
    ranked_evidence: list[dict],
    merged_map: dict,
    component_resolution: dict | None = None,
    cause_signals: set[str] | None = None,
) -> dict | None:
    """
    When a service has multiple components, run T0 selection per component
    and compare across components using causal ordering.
    """
    if cause_signals is None:
        cause_signals = _get_cause_signals()
    if not component_resolution:
        return None

    components = component_resolution.get("components") or []
    if len(components) < 2:
        return None

    component_names = {c.get("name", "") for c in components if c.get("name")}

    by_component: dict[str, list[tuple[int, dict]]] = {}
    for i, ev in enumerate(ranked_evidence):
        svc = ev.get("service") or ev.get("component") or ""
        matched_component = None
        for comp_name in component_names:
            if comp_name in svc or svc in comp_name:
                matched_component = comp_name
                break
        if matched_component:
            by_component.setdefault(matched_component, []).append((i, ev))

    if len(by_component) < 2:
        return None

    component_best: list[dict] = []
    for comp_name, comp_evidence in by_component.items():
        # Build an index→evidence map from the tuples so we avoid ranked_evidence.index()
        comp_roots = []
        for idx, ev in comp_evidence:
            if merged_map.get(idx) and merged_map[idx].role == "root_cause":
                comp_roots.append((idx, ev))
        if comp_roots:
            comp_roots.sort(key=lambda pair: (
                merged_map.get(pair[0], _CandidateItem(
                    index=0, role="unknown", priority=10, corroboration_score=0,
                )).priority,
                pair[1].get("timestamp") or "9999",
            ))
            best_idx, best_ev = comp_roots[0]
            best_comp = {**best_ev, "_component": comp_name}
            component_best.append(best_comp)

    if not component_best:
        return None

    component_best.sort(key=lambda ev: (
        0 if (ev.get("signal_type") or "").lower() in cause_signals else 1,
        ev.get("timestamp") or "9999",
    ))

    return component_best[0]


# ── Improvement 11: Time Window Expansion Suggestion ─────────────────────────

def _suggest_window_expansion(
    best: dict,
    ranked_evidence: list[dict],
    agent_findings: list[dict],
    cause_signals: set[str] | None = None,
    effect_signals: set[str] | None = None,
) -> dict | None:
    """
    After T0 detection, check if the result suggests the real cause
    might be BEFORE the investigation window.
    """
    if cause_signals is None:
        cause_signals = _get_cause_signals()
    if effect_signals is None:
        effect_signals = _get_effect_signals()

    if not best:
        return None

    best_signal = (best.get("signal_type") or "").lower()
    reasons: list[str] = []

    cause_signals_present = any(
        (ev.get("signal_type") or "").lower() in cause_signals
        for ev in ranked_evidence
    )
    if not cause_signals_present and best_signal in effect_signals:
        reasons.append(
            f"Only effect signals found (best: {best_signal}). "
            f"Root cause may precede the investigation window."
        )

    best_conf = best.get("confidence") or best.get("rank_score") or 0
    if isinstance(best_conf, str):
        best_conf = {"low": 0.3, "medium": 0.5, "high": 0.8}.get(best_conf, 0.3)
    if best_conf < 0.4:
        reasons.append(
            f"T0 confidence is low ({best_conf:.2f}). "
            f"More context from an expanded window may help."
        )

    if not reasons:
        return None

    return {
        "should_expand": True,
        "suggested_expansion": "2x",
        "reasons": reasons,
        "note": (
            "T0 detection suggests the root cause may have originated "
            "before the current investigation window. Consider expanding "
            "the time window backward to capture deployment or config changes."
        ),
    }


# ── Public API ────────────────────────────────────────────────────────────────

def detect(
    ranked_evidence: list[dict],
    timeline: list[dict],
    agent_findings: list[dict] | None = None,
    structured_metrics: dict | None = None,
    trace_data: list[dict] | None = None,
    enriched_trace: dict | None = None,
    component_resolution: dict | None = None,
) -> dict:
    if not ranked_evidence and not timeline:
        return _empty("No evidence or timeline available.")

    # Snapshot config-driven signal sets once per detect() call
    # to avoid repeated config lookups and ensure consistency
    cause_signals = _get_cause_signals()
    effect_signals = _get_effect_signals()

    # ── Improvement 7: Trace-derived T0 (highest priority) ──
    trace_t0 = _detect_trace_t0(trace_data or [], enriched_trace)

    # ── Improvement 1: Metric change-point detection ──
    metric_candidates = _detect_metric_change_points(structured_metrics)

    # ── Improvement 3: Temporal clustering ──
    cluster_candidates = _temporal_cluster_candidates(ranked_evidence)

    # ── Improvement 9: Recurrence detection ──
    service_name = ""
    for ev in ranked_evidence:
        if ev.get("service"):
            service_name = ev["service"]
            break
    signal_types = {
        (ev.get("signal_type") or ev.get("signal") or "").lower()
        for ev in ranked_evidence
    }
    recurrence = _check_recurrence(service_name, signal_types)

    # Step 1: Tiered classification
    # Tier 1+2: Deterministic rules (fast, reliable, no LLM)
    rule_map = _deterministic_classify(ranked_evidence)

    # Tier 3: LLM classifies ONLY ambiguous signals (with rule context)
    llm_map = _llm_classify_candidates(ranked_evidence, rule_map)

    # Merge: rules take priority over LLM on any conflict
    merged_map = {**llm_map, **rule_map}

    # ── Improvement 5: Deployment proximity boost ──
    merged_map = _boost_deployment_proximity(ranked_evidence, merged_map)

    # ── Improvement 6: Negative evidence rules ──
    merged_map, negative_notes = _apply_negative_evidence(
        ranked_evidence, merged_map, agent_findings or []
    )

    # ── Improvement 9: Recurrence priority boost ──
    if recurrence.get("has_match"):
        matched_sig = recurrence["matched_signal"]
        for i, ev in enumerate(ranked_evidence):
            sig = (ev.get("signal_type") or "").lower()
            if sig == matched_sig and i in merged_map:
                item = merged_map[i]
                merged_map[i] = _CandidateItem(
                    index=i,
                    role="root_cause",
                    priority=max(1, item.priority - 2),
                    corroboration_score=min(1.0, item.corroboration_score + 0.2),
                )

    # Step 2: Filter to root-cause candidates
    root_candidates = _extract_root_candidates(ranked_evidence, merged_map)

    # Step 3: Fallback to highest-ranked items if nothing found
    if not root_candidates:
        root_candidates = _fallback_candidates(ranked_evidence)

    if not root_candidates:
        return _empty("No root-cause signals found in evidence.")

    # ── Merge trace, metric, and cluster candidates ──
    # Trace T0 gets highest priority
    if trace_t0:
        root_candidates = [trace_t0] + root_candidates

    # Metric change-points that are EARLIER than the best event-based candidate
    if metric_candidates and root_candidates:
        earliest_event = root_candidates[0].get("timestamp", "9999")
        for mc in metric_candidates:
            if mc["timestamp"] < earliest_event:
                root_candidates.insert(0, mc)

    # Cluster candidates that are earlier or same time as best
    if cluster_candidates and root_candidates:
        cluster_ts = cluster_candidates[0].get("timestamp", "9999")
        best_ts = root_candidates[0].get("timestamp", "9999")
        if cluster_ts <= best_ts:
            root_candidates = cluster_candidates + root_candidates

    # ── Improvement 10: Multi-component T0 ──
    multi_comp_t0 = _per_component_t0(ranked_evidence, merged_map, component_resolution, cause_signals)

    # ── Improvement 8: Pick best with causal ordering ──
    if multi_comp_t0:
        best = multi_comp_t0
    else:
        best = _pick_best_with_causal_ordering(root_candidates, merged_map, cause_signals=cause_signals, effect_signals=effect_signals)

    t0_component = (
        best.get("_component")
        or best.get("component")
        or best.get("service")
        or ""
    )

    # Step 5: Gather supporting evidence
    supporting = _gather_supporting(best, ranked_evidence)

    # Step 6: Score confidence
    confidence_score, confidence_label = _score_confidence(
        best, supporting, ranked_evidence, agent_findings or [], merged_map
    )

    # ── Improvement 3: Cluster boost ──
    cluster_boost = best.get("_cluster_boost", 0)
    if cluster_boost > 0:
        confidence_score += cluster_boost * (1.0 - confidence_score)

    # ── Improvement 9: Recurrence boost ──
    if recurrence.get("has_match"):
        confidence_score += recurrence["confidence_boost"] * (1.0 - confidence_score)

    # ── Improvement 4: Coverage-aware confidence cap ──
    sources_present = {
        ev.get("agent") or ev.get("source")
        for ev in ranked_evidence
        if ev.get("agent") or ev.get("source")
    } - {"", None}

    expected_sources = {"k8s", "gcp", "code", "knowledge"}
    coverage_ratio = len(sources_present & expected_sources) / len(expected_sources)
    missing_sources = expected_sources - sources_present

    coverage_limitations: list[str] = []

    if coverage_ratio < 0.5:
        if confidence_label == "high":
            confidence_label = "medium"
            confidence_score = min(confidence_score, 0.65)
        coverage_limitations.append(
            f"T0 confidence capped: only {len(sources_present & expected_sources)}/{len(expected_sources)} "
            f"sources checked. Missing: {', '.join(sorted(missing_sources))}"
        )
    elif coverage_ratio < 0.75:
        if confidence_label == "high":
            confidence_label = "medium"
            confidence_score = min(confidence_score, 0.68)
        coverage_limitations.append(
            f"T0 limited by coverage: missing {', '.join(sorted(missing_sources))}"
        )

    # ── Improvement 12: Historical calibration ──
    detection_method = best.get("method", "tiered_rules")
    best_signal = (best.get("signal_type") or best.get("signal") or "").lower()
    try:
        from src.intelligence.t0.calibrator import calibrate_confidence
        calibrated_score, calibration_note = calibrate_confidence(
            raw_confidence=confidence_score,
            signal_type=best_signal,
            detection_method=detection_method,
        )
    except Exception:
        calibrated_score = confidence_score
        calibration_note = "calibration unavailable"

    # Re-derive label from calibrated score
    if calibrated_score >= 0.70:
        confidence_label = "high"
    elif calibrated_score >= 0.45:
        confidence_label = "medium"
    else:
        confidence_label = "low"

    # Step 7: Build reason string
    reason = _build_reason(best, supporting, timeline)

    return {
        "t0_timestamp":              best.get("timestamp"),
        "t0_service":                best.get("service") or "",
        "t0_component":              t0_component,
        "t0_signal":                 best.get("signal_type") or best.get("signal") or "",
        "reason":                    reason,
        "confidence":                confidence_label,
        "confidence_score":          round(calibrated_score, 3),
        "raw_confidence_score":      round(confidence_score, 3),
        "supporting_evidence":       supporting[:5],
        "coverage_ratio":            round(coverage_ratio, 2),
        "missing_sources":           sorted(missing_sources),
        "coverage_limitations":      coverage_limitations,
        "negative_evidence":         negative_notes,
        "detection_method":          detection_method,
        "recurrence":                recurrence if recurrence.get("has_match") else None,
        "calibration_note":          calibration_note,
        "window_expansion_suggestion": _suggest_window_expansion(
            best, ranked_evidence, agent_findings or [],
            cause_signals=cause_signals, effect_signals=effect_signals,
        ),
    }


# ── LLM batch classification ──────────────────────────────────────────────────

def _llm_classify_candidates(
    ranked_evidence: list[dict],
    rule_map: dict[int, _CandidateItem],
) -> dict[int, _CandidateItem]:
    """
    Classify ONLY ambiguous evidence items (those not handled by deterministic rules).
    Provides rule-classified context so LLM can reason about remaining signals.
    Returns index → _CandidateItem map for ambiguous items only.
    """
    if not ranked_evidence:
        return {}

    # Identify ambiguous indices (not already classified by rules)
    ambiguous_indices = [
        i for i in range(min(len(ranked_evidence), 40))
        if i not in rule_map
    ]

    # If rules classified everything, no LLM call needed
    if not ambiguous_indices:
        return {}

    try:
        from langchain_core.prompts import ChatPromptTemplate
        from src.core.llm import get_chat_llm

        # Build context string from rule-classified items
        context_lines = []
        for idx, item in rule_map.items():
            if idx < len(ranked_evidence):
                ev = ranked_evidence[idx]
                svc = ev.get("service") or ev.get("source") or "unknown"
                summary = (ev.get("summary") or ev.get("description") or "")[:120]
                context_lines.append(f"- [{svc}] {summary} → {item.role}")
        already_classified = "\n".join(context_lines[:15]) if context_lines else "None yet."

        # Build items for ambiguous signals — FULL text, no 180-char truncation
        texts = []
        for i in ambiguous_indices:
            ev = ranked_evidence[i]
            svc = ev.get("service") or ev.get("source") or "unknown"
            summary = ev.get("summary") or ev.get("description") or ev.get("issue") or ""
            texts.append(f"{i}: [{svc}] {summary[:400]}")

        prompt = ChatPromptTemplate.from_messages([
            ("system", _CLASSIFY_PROMPT),
            ("human", "Classify all items."),
        ])
        llm = get_chat_llm().with_structured_output(_CandidateBatch)
        result: _CandidateBatch = (prompt | llm).invoke({
            "items": "\n".join(texts),
            "already_classified": already_classified,
        })
        return {item.index: item for item in result.items if item.index in ambiguous_indices}
    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[t0_detector] llm_classify failed, rules still active: {e}")
        return {}


# ── Candidate extraction ──────────────────────────────────────────────────────

def _extract_root_candidates(ranked_evidence: list[dict], merged_map: dict[int, _CandidateItem]) -> list[dict]:
    """
    Filter to root_cause items from merged classification (rules + LLM).
    Sort by priority asc, then earliest timestamp.
    """
    if not merged_map:
        return []  # triggers _fallback_candidates

    candidates = [
        ev for i, ev in enumerate(ranked_evidence)
        if merged_map.get(i) and merged_map[i].role == "root_cause"
    ]
    candidates.sort(key=lambda ev: (
        merged_map[ranked_evidence.index(ev)].priority
        if ev in ranked_evidence and ranked_evidence.index(ev) in merged_map else 99,
        ev.get("timestamp") or "9999",
    ))
    return candidates


def _fallback_candidates(ranked_evidence: list[dict]) -> list[dict]:
    """
    Fallback: return the highest-ranked items with a timestamp,
    excluding pure noise.
    """
    return [
        ev for ev in ranked_evidence
        if ev.get("timestamp")
        and ev.get("evidence_role") not in ("noise",)
        and ev.get("rank_score", 0) >= 0.25
    ][:5]


# ── Best candidate selection ──────────────────────────────────────────────────

def _pick_best(candidates: list[dict], llm_map: dict[int, _CandidateItem] | None = None) -> dict:
    """Already sorted by LLM priority + timestamp — first item is best."""
    return candidates[0] if candidates else {}


# ── Supporting evidence ───────────────────────────────────────────────────────

def _gather_supporting(best: dict, ranked_evidence: list[dict]) -> list[dict]:
    """
    Find other evidence items that corroborate the best candidate:
    - Same service, different source/agent
    - Same signal type, different service (pattern corroboration)
    - Items with timestamp close to best (within 2 minutes)
    """
    if not best:
        return []

    best_service = best.get("service") or ""
    best_signal = (best.get("signal_type") or best.get("signal") or "").lower()
    best_ts = best.get("timestamp")
    best_id = id(best)

    supporting = []
    for ev in ranked_evidence:
        if id(ev) == best_id:
            continue
        if ev.get("evidence_role") == "noise":
            continue

        svc = ev.get("service") or ""
        sig = (ev.get("signal_type") or ev.get("signal") or "").lower()
        ts = ev.get("timestamp")

        # Same service, any signal
        if svc and svc == best_service:
            supporting.append(ev)
            continue

        # Same signal type, any service
        if sig and sig == best_signal and sig not in ("unknown", "error_log"):
            supporting.append(ev)
            continue

        # Temporally close (within 2 minutes of best)
        if best_ts and ts and _within_minutes(best_ts, ts, 2):
            supporting.append(ev)

    # Deduplicate and cap
    seen = set()
    deduped = []
    for ev in supporting:
        key = (ev.get("service"), ev.get("signal_type"), ev.get("summary", "")[:60])
        if key not in seen:
            seen.add(key)
            deduped.append(ev)

    return deduped[:10]


# ── Confidence scoring ────────────────────────────────────────────────────────

def _score_confidence(
    best: dict,
    supporting: list[dict],
    ranked_evidence: list[dict],
    agent_findings: list[dict],
    llm_map: dict[int, _CandidateItem] | None = None,
) -> tuple[float, str]:
    if not best:
        return 0.0, "low"

    score = float(best.get("rank_score") or best.get("confidence") or 0.3)

    # Boost: LLM corroboration scores from all supporting items
    # Use diminishing returns: each boost adds less than the previous
    if llm_map and ranked_evidence:
        corroboration_scores = [
            llm_map[i].corroboration_score
            for i, ev in enumerate(ranked_evidence)
            if i in llm_map and ev in supporting
        ]
        if corroboration_scores:
            # Diminishing: boost = max_corr × 0.15 × (1 - score) to avoid saturation
            max_corr = max(corroboration_scores)
            score += max_corr * 0.15 * (1.0 - score)

    # Boost: supporting evidence from different agents
    # Diminishing returns to preserve differentiation at high confidence
    supporting_agents = {
        ev.get("agent") or ev.get("source") for ev in supporting
        if ev.get("agent") or ev.get("source")
    }
    best_agent = best.get("agent") or best.get("source") or ""
    other_agents = supporting_agents - {best_agent}
    if len(other_agents) >= 2:
        score += 0.12 * (1.0 - score)
    elif len(other_agents) == 1:
        score += 0.06 * (1.0 - score)

    # Boost: agent_findings suspected_root_cause mentions same service
    best_service = (best.get("service") or "").lower()
    if best_service:
        for finding in agent_findings:
            rc = (finding.get("suspected_root_cause") or "").lower()
            if best_service in rc:
                score += 0.08 * (1.0 - score)
                break

    score = max(0.0, min(1.0, score))
    if score >= 0.70:
        label = "high"
    elif score >= 0.45:
        label = "medium"
    else:
        label = "low"

    return score, label


# ── Reason builder ────────────────────────────────────────────────────────────

def _build_reason(
    best: dict,
    supporting: list[dict],
    timeline: list[dict],
) -> str:
    """
    Build a human-readable explanation of why this T0 was selected.

    Example:
    "T0 selected as catalog-api OOMKilled at 10:12 because it occurred before
    schedulering-service 503s and has K8s restart evidence."
    """
    if not best:
        return "No T0 candidate identified."

    service = best.get("service") or "unknown service"
    signal = (best.get("signal_type") or best.get("signal") or "unknown signal").upper()
    summary = best.get("summary") or best.get("description") or ""
    ts = best.get("timestamp") or ""
    ts_short = _format_ts(ts)

    parts = [f"T0 selected as {service} [{signal}] at {ts_short}"]

    if summary:
        parts.append(f"— {summary[:100]}")

    # Mention if it precedes later timeline events (symptoms follow root cause)
    symptom_items = [
        t for t in timeline
        if t.get("timestamp", "") > ts
    ]
    if symptom_items:
        first_symptom = symptom_items[0]
        sym_svc = first_symptom.get("service") or ""
        sym_ts = _format_ts(first_symptom.get("timestamp") or "")
        parts.append(
            f"because it occurred before {sym_svc} symptom at {sym_ts}"
            if sym_svc else f"because it preceded downstream symptoms at {sym_ts}"
        )

    # Mention corroborating sources
    corroborating_sources = list({
        ev.get("agent") or ev.get("source")
        for ev in supporting
        if ev.get("agent") or ev.get("source")
    })
    if corroborating_sources:
        parts.append(f"with corroboration from {', '.join(corroborating_sources[:3])}")

    return ". ".join(parts) + "."


# ── Helpers ───────────────────────────────────────────────────────────────────

def _empty(reason: str) -> dict:
    return {
        "t0_timestamp":        None,
        "t0_service":          None,
        "t0_signal":           None,
        "reason":              reason,
        "confidence":          "low",
        "confidence_score":    0.0,
        "supporting_evidence": [],
    }


def _within_minutes(ts_a: str, ts_b: str, minutes: int) -> bool:
    try:
        a = datetime.fromisoformat(ts_a.replace("Z", "+00:00"))
        b = datetime.fromisoformat(ts_b.replace("Z", "+00:00"))
        return abs((a - b).total_seconds()) <= minutes * 60
    except Exception:
        return False


def _format_ts(ts: str) -> str:
    if not ts:
        return "unknown time"
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.strftime("%H:%M:%S UTC")
    except Exception:
        return ts[:19]
