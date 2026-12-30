"""
Trace Comparator
=================
Compares a current (failing) trace against a FlowGoldenTrace to produce
structured deviation evidence for the RCA pipeline.

Input:
    golden       FlowGoldenTrace   — expected hop sequence
    current_hops list[dict]        — actual hops observed in the failing trace

    Each current hop dict:
    {
        "service":      str,
        "operation":    str,          # optional
        "latency_ms":   float,        # 0 if unknown
        "status":       str,          # "ok" | "error" | "timeout" | ""
        "error":        str,          # error message if any
        "timestamp":    str,          # ISO timestamp, optional
    }

Output (TraceComparison):
{
    "matched":              bool,
    "missing_services":     list[str],   # required hops absent from current trace
    "extra_services":       list[str],   # hops in current but not in golden
    "latency_regressions":  list[dict],  # {service, expected_ms, actual_ms, ratio}
    "failed_service":       str,         # first hop with status=error/timeout
    "first_failed_hop":     str,         # same as failed_service (alias)
    "confidence":           str,         # "low" | "medium" | "high"
    "deviation_summary":    str,         # human-readable one-paragraph summary
}

Confidence scoring:
    high   — required service missing OR latency ratio >= 5x OR error status
    medium — latency ratio >= 2x OR extra services present
    low    — no deviations found (traces match)

to_evidence_items() converts a TraceComparison into ranked_evidence dicts
that the confidence engine and RCA generator can consume directly.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict

from src.intelligence.service_intelligence.golden_trace import FlowGoldenTrace, FlowStep

# ── Thresholds ────────────────────────────────────────────────────────────────

_LATENCY_HIGH_RATIO   = 5.0   # >= 5x → high confidence regression
_LATENCY_MEDIUM_RATIO = 2.0   # >= 2x → medium confidence regression
_MIN_LATENCY_MS       = 10.0  # ignore sub-10ms latency comparisons (noise)


# ── Output schema ─────────────────────────────────────────────────────────────

@dataclass
class LatencyRegression:
    service:     str
    operation:   str
    expected_ms: float
    actual_ms:   float
    ratio:       float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TraceComparison:
    matched:             bool             = True
    missing_services:    list[str]        = field(default_factory=list)
    extra_services:      list[str]        = field(default_factory=list)
    latency_regressions: list[dict]       = field(default_factory=list)
    failed_service:      str             = ""
    first_failed_hop:    str             = ""   # alias for failed_service
    confidence:          str             = "low"
    deviation_summary:   str             = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ── Public API ────────────────────────────────────────────────────────────────

def compare(
    golden: FlowGoldenTrace,
    current_hops: list[dict],
) -> TraceComparison:
    """
    Compare a current trace against the golden flow sequence.

    Returns a TraceComparison with all deviations classified.
    """
    if not golden or not golden.normal_sequence:
        return TraceComparison(
            matched=True,
            deviation_summary="No golden trace available — comparison skipped.",
        )

    current_by_service = _index_by_service(current_hops)
    golden_services    = {step.service for step in golden.normal_sequence}
    current_services   = set(current_by_service.keys())

    # ── Missing required services ─────────────────────────────────────────────
    missing: list[str] = [
        step.service
        for step in golden.normal_sequence
        if step.required and step.service not in current_services
    ]

    # ── Extra services (in current but not in golden) ─────────────────────────
    extra: list[str] = sorted(current_services - golden_services)

    # ── Latency regressions ───────────────────────────────────────────────────
    regressions: list[dict] = []
    for step in golden.normal_sequence:
        if step.expected_latency_ms < _MIN_LATENCY_MS:
            continue
        hop = current_by_service.get(step.service)
        if hop is None:
            continue
        actual_ms = float(hop.get("latency_ms") or 0.0)
        if actual_ms < _MIN_LATENCY_MS:
            continue
        ratio = actual_ms / step.expected_latency_ms
        if ratio >= _LATENCY_MEDIUM_RATIO:
            regressions.append(LatencyRegression(
                service=step.service,
                operation=step.operation or hop.get("operation", ""),
                expected_ms=step.expected_latency_ms,
                actual_ms=actual_ms,
                ratio=round(ratio, 2),
            ).to_dict())

    # ── First failed hop ──────────────────────────────────────────────────────
    failed_service = _find_first_failure(golden.normal_sequence, current_by_service)

    # ── Confidence ────────────────────────────────────────────────────────────
    confidence = _score_confidence(missing, regressions, failed_service)

    # ── matched flag ─────────────────────────────────────────────────────────
    matched = not missing and not regressions and not failed_service

    # ── Deviation summary ─────────────────────────────────────────────────────
    summary = _build_summary(
        golden, missing, extra, regressions, failed_service, matched
    )

    return TraceComparison(
        matched=matched,
        missing_services=missing,
        extra_services=extra,
        latency_regressions=regressions,
        failed_service=failed_service,
        first_failed_hop=failed_service,
        confidence=confidence,
        deviation_summary=summary,
    )


def to_evidence_items(
    comparison: TraceComparison,
    reported_service: str = "",
    timestamp: str = "",
) -> list[dict]:
    """
    Convert a TraceComparison into evidence dicts for ranked_evidence.

    Each deviation becomes one evidence item with:
        signal_type = "trace"
        source      = "golden_trace_comparison"
        confidence  = mapped from comparison.confidence
        summary     = deviation description
    """
    if comparison.matched:
        return []

    conf_map = {"high": 0.85, "medium": 0.65, "low": 0.40}
    base_conf = conf_map.get(comparison.confidence, 0.40)
    items: list[dict] = []

    # One item per missing required service
    for svc in comparison.missing_services:
        items.append(_ev(
            service=svc or reported_service,
            summary=f"Required service {svc!r} missing from trace — expected in golden path",
            confidence=min(1.0, base_conf + 0.10),  # missing required = stronger signal
            timestamp=timestamp,
            severity="error",
        ))

    # One item per latency regression
    for reg in comparison.latency_regressions:
        svc   = reg["service"]
        ratio = reg["ratio"]
        exp   = reg["expected_ms"]
        act   = reg["actual_ms"]
        sev   = "error" if ratio >= _LATENCY_HIGH_RATIO else "warning"
        items.append(_ev(
            service=svc,
            summary=(
                f"Latency regression at {svc}: {act:.0f}ms vs golden {exp:.0f}ms "
                f"({ratio:.1f}x above baseline)"
            ),
            confidence=min(1.0, base_conf + (0.10 if ratio >= _LATENCY_HIGH_RATIO else 0.0)),
            timestamp=timestamp,
            severity=sev,
        ))

    # One item for the first failed hop
    if comparison.failed_service:
        svc = comparison.failed_service
        items.append(_ev(
            service=svc,
            summary=(
                f"Current trace fails at {svc} — golden trace expects success at this hop"
            ),
            confidence=min(1.0, base_conf + 0.10),
            timestamp=timestamp,
            severity="error",
        ))

    return items


# ── Helpers ───────────────────────────────────────────────────────────────────

def _index_by_service(hops: list[dict]) -> dict[str, dict]:
    """
    Index current hops by service name.
    If a service appears multiple times, keep the one with the worst status
    (error > timeout > ok) or highest latency.
    """
    index: dict[str, dict] = {}
    for hop in hops:
        svc = (hop.get("service") or "").strip()
        if not svc:
            continue
        existing = index.get(svc)
        if existing is None:
            index[svc] = hop
        else:
            # Prefer error/timeout over ok
            if _status_rank(hop.get("status", "")) > _status_rank(existing.get("status", "")):
                index[svc] = hop
    return index


def _status_rank(status: str) -> int:
    return {"error": 2, "timeout": 1}.get((status or "").lower(), 0)


def _find_first_failure(
    sequence: list[FlowStep],
    current_by_service: dict[str, dict],
) -> str:
    """
    Walk the golden sequence in order and return the first service
    that has status=error or status=timeout in the current trace.
    """
    for step in sequence:
        hop = current_by_service.get(step.service)
        if hop is None:
            continue
        status = (hop.get("status") or "").lower()
        if status in ("error", "timeout"):
            return step.service
    return ""


def _score_confidence(
    missing: list[str],
    regressions: list[dict],
    failed_service: str,
) -> str:
    if missing or failed_service:
        return "high"
    if regressions:
        max_ratio = max((r["ratio"] for r in regressions), default=0.0)
        if max_ratio >= _LATENCY_HIGH_RATIO:
            return "high"
        return "medium"
    return "low"


def _build_summary(
    golden: FlowGoldenTrace,
    missing: list[str],
    extra: list[str],
    regressions: list[dict],
    failed_service: str,
    matched: bool,
) -> str:
    if matched:
        return (
            f"Current trace matches golden path for {golden.service} "
            f"flow '{golden.flow_name}'."
        )

    parts: list[str] = [
        f"Trace deviation detected for {golden.service} flow '{golden.flow_name}'."
    ]

    if failed_service:
        parts.append(
            f"Current trace fails at {failed_service!r} — "
            f"golden trace expects success at this hop."
        )

    if missing:
        parts.append(
            f"Required service(s) missing from trace: {', '.join(missing)}."
        )

    if regressions:
        worst = max(regressions, key=lambda r: r["ratio"])
        parts.append(
            f"Latency regression at {worst['service']!r}: "
            f"{worst['actual_ms']:.0f}ms vs golden {worst['expected_ms']:.0f}ms "
            f"({worst['ratio']:.1f}x)."
        )

    if extra:
        parts.append(f"Unexpected services in trace: {', '.join(extra[:3])}.")

    return " ".join(parts)


def _ev(
    service: str,
    summary: str,
    confidence: float,
    timestamp: str,
    severity: str,
) -> dict:
    return {
        "source":      "golden_trace_comparison",
        "agent":       "gcp",          # trace data comes from GCP
        "service":     service,
        "signal_type": "trace",
        "signal":      "trace",
        "severity":    severity,
        "summary":     summary,
        "description": summary,
        "confidence":  round(confidence, 3),
        "timestamp":   timestamp or None,
        "evidence_role": "root_cause" if severity == "error" else "contributing_factor",
    }
