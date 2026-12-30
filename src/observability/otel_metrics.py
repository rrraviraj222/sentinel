"""
OpenTelemetry Metrics for Sentinel
=====================================
Defines application-level metrics exported to GCP Cloud Monitoring.

Metrics:
- investigation_duration_seconds (histogram) — total investigation time
- investigation_count (counter) — total investigations started
- node_duration_ms (histogram) — per-node execution time
- node_errors_total (counter) — per-node error count
- llm_calls_total (counter) — LLM invocations by model
- llm_latency_ms (histogram) — LLM call latency by caller/model
- llm_input_tokens (counter) — total input tokens consumed
- llm_output_tokens (counter) — total output tokens consumed
- active_investigations (gauge) — concurrent investigations in progress

These mirror the pattern from analytics-service-backend's MetricsService
(counters, histograms, gauges) but use OTel SDK instead of prom-client.
"""

from __future__ import annotations

from opentelemetry import metrics

from src.observability.otel_setup import get_meter

# ── Lazy metric initialization ────────────────────────────────────────────────
# Metrics are created on first use to avoid import-time side effects.

_investigation_duration: metrics.Histogram | None = None
_investigation_count: metrics.Counter | None = None
_node_duration: metrics.Histogram | None = None
_node_errors: metrics.Counter | None = None
_llm_calls: metrics.Counter | None = None
_llm_latency: metrics.Histogram | None = None
_llm_input_tokens: metrics.Counter | None = None
_llm_output_tokens: metrics.Counter | None = None
_active_investigations: metrics.UpDownCounter | None = None


def _get_investigation_duration() -> metrics.Histogram:
    global _investigation_duration
    if _investigation_duration is None:
        meter = get_meter()
        _investigation_duration = meter.create_histogram(
            name="sentinel.investigation.duration",
            description="Total investigation duration in seconds",
            unit="s",
        )
    return _investigation_duration


def _get_investigation_count() -> metrics.Counter:
    global _investigation_count
    if _investigation_count is None:
        meter = get_meter()
        _investigation_count = meter.create_counter(
            name="sentinel.investigation.count",
            description="Total number of investigations started",
            unit="1",
        )
    return _investigation_count


def _get_node_duration() -> metrics.Histogram:
    global _node_duration
    if _node_duration is None:
        meter = get_meter()
        _node_duration = meter.create_histogram(
            name="sentinel.node.duration",
            description="Graph node execution duration in milliseconds",
            unit="ms",
        )
    return _node_duration


def _get_node_errors() -> metrics.Counter:
    global _node_errors
    if _node_errors is None:
        meter = get_meter()
        _node_errors = meter.create_counter(
            name="sentinel.node.errors",
            description="Total node execution errors",
            unit="1",
        )
    return _node_errors


def _get_llm_calls() -> metrics.Counter:
    global _llm_calls
    if _llm_calls is None:
        meter = get_meter()
        _llm_calls = meter.create_counter(
            name="sentinel.llm.calls",
            description="Total LLM invocations",
            unit="1",
        )
    return _llm_calls


def _get_llm_latency() -> metrics.Histogram:
    global _llm_latency
    if _llm_latency is None:
        meter = get_meter()
        _llm_latency = meter.create_histogram(
            name="sentinel.llm.latency",
            description="LLM call latency in milliseconds",
            unit="ms",
        )
    return _llm_latency


def _get_llm_input_tokens() -> metrics.Counter:
    global _llm_input_tokens
    if _llm_input_tokens is None:
        meter = get_meter()
        _llm_input_tokens = meter.create_counter(
            name="sentinel.llm.input_tokens",
            description="Total LLM input tokens consumed",
            unit="1",
        )
    return _llm_input_tokens


def _get_llm_output_tokens() -> metrics.Counter:
    global _llm_output_tokens
    if _llm_output_tokens is None:
        meter = get_meter()
        _llm_output_tokens = meter.create_counter(
            name="sentinel.llm.output_tokens",
            description="Total LLM output tokens generated",
            unit="1",
        )
    return _llm_output_tokens


def _get_active_investigations() -> metrics.UpDownCounter:
    global _active_investigations
    if _active_investigations is None:
        meter = get_meter()
        _active_investigations = meter.create_up_down_counter(
            name="sentinel.investigation.active",
            description="Number of investigations currently in progress",
            unit="1",
        )
    return _active_investigations


# ── Public recording functions ────────────────────────────────────────────────


def record_investigation_duration(duration_s: float, **labels) -> None:
    _get_investigation_duration().record(duration_s, attributes=labels)


def increment_investigation_count(**labels) -> None:
    _get_investigation_count().add(1, attributes=labels)


def record_node_duration(node_name: str, duration_ms: float) -> None:
    _get_node_duration().record(duration_ms, attributes={"node": node_name})


def increment_node_error(node_name: str) -> None:
    _get_node_errors().add(1, attributes={"node": node_name})


def increment_llm_call(model: str = "unknown") -> None:
    _get_llm_calls().add(1, attributes={"model": model})


def record_llm_latency(latency_ms: float, caller: str = "", model: str = "unknown") -> None:
    _get_llm_latency().record(latency_ms, attributes={"caller": caller, "model": model})


def record_llm_tokens(
    input_tokens: int,
    output_tokens: int,
    caller: str = "",
    model: str = "unknown",
    investigation_id: str = "",
) -> None:
    attrs = {"caller": caller, "model": model}
    if investigation_id:
        attrs["investigation_id"] = investigation_id
    if input_tokens > 0:
        _get_llm_input_tokens().add(input_tokens, attributes=attrs)
    if output_tokens > 0:
        _get_llm_output_tokens().add(output_tokens, attributes=attrs)


def investigation_started() -> None:
    _get_active_investigations().add(1)


def investigation_finished() -> None:
    _get_active_investigations().add(-1)
