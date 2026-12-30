"""
OpenTelemetry Middleware for Investigation Pipeline
=====================================================
Provides decorators and context managers to instrument graph nodes,
LLM calls, and external service calls as OTel spans.

Each investigation is a root trace. Each graph node is a child span.
investigation_id is attached as a span attribute for GCP Trace filtering.

Usage:
    from src.observability.otel_middleware import trace_node, trace_investigation

    # Wrap an entire investigation
    with trace_investigation(investigation_id="a1b2c3d4"):
        result = graph.invoke(state)

    # Decorate a graph node
    @trace_node("gather_k8s_evidence")
    def gather_k8s_evidence(state):
        ...
"""

from __future__ import annotations

import time
import functools
from contextlib import contextmanager
from typing import Callable, Any

from opentelemetry import trace
from opentelemetry.trace import StatusCode, Span

from src.observability.otel_setup import get_tracer
from src.observability.otel_metrics import (
    record_investigation_duration,
    record_node_duration,
    increment_investigation_count,
    increment_node_error,
    increment_llm_call,
)

# ── Investigation-level tracing ───────────────────────────────────────────────


@contextmanager
def trace_investigation(
    investigation_id: str,
    user_id: str = "",
    query: str = "",
):
    """Context manager that creates a root span for the entire investigation.

    Usage:
        with trace_investigation("a1b2c3d4", user_id="user@example.com"):
            result = graph.invoke(state)
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(
        "investigation",
        attributes={
            "investigation.id": investigation_id,
            "investigation.query": query[:200] if query else "",
        },
    ) as span:
        start = time.perf_counter()
        increment_investigation_count()
        try:
            yield span
            span.set_status(StatusCode.OK)
        except Exception as e:
            span.set_status(StatusCode.ERROR, str(e))
            span.record_exception(e)
            raise
        finally:
            duration_s = time.perf_counter() - start
            span.set_attribute("investigation.duration_s", round(duration_s, 3))
            record_investigation_duration(duration_s)


# ── Node-level tracing ────────────────────────────────────────────────────────


def trace_node(node_name: str) -> Callable:
    """Decorator that wraps a graph node function as a child span.

    Usage:
        @trace_node("gather_k8s_evidence")
        def gather_k8s_evidence(state: dict) -> dict:
            ...
    """
    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            tracer = get_tracer()
            with tracer.start_as_current_span(
                f"node.{node_name}",
                attributes={"node.name": node_name},
            ) as span:
                start = time.perf_counter()
                try:
                    result = func(*args, **kwargs)
                    span.set_status(StatusCode.OK)
                    return result
                except Exception as e:
                    span.set_status(StatusCode.ERROR, str(e))
                    span.record_exception(e)
                    increment_node_error(node_name)
                    raise
                finally:
                    duration_ms = (time.perf_counter() - start) * 1000
                    span.set_attribute("node.duration_ms", round(duration_ms, 1))
                    record_node_duration(node_name, duration_ms)
        return wrapper
    return decorator


# ── LLM call tracing ─────────────────────────────────────────────────────────


@contextmanager
def trace_llm_call(
    model: str = "",
    operation: str = "invoke",
    prompt_tokens: int = 0,
):
    """Context manager for tracing individual LLM calls.

    Usage:
        with trace_llm_call(model="bedrock/claude", operation="classify"):
            response = llm.invoke(prompt)
    """
    tracer = get_tracer()
    with tracer.start_as_current_span(
        f"llm.{operation}",
        attributes={
            "llm.model": model,
            "llm.operation": operation,
            "llm.prompt_tokens": prompt_tokens,
        },
    ) as span:
        start = time.perf_counter()
        increment_llm_call(model)
        try:
            yield span
            span.set_status(StatusCode.OK)
        except Exception as e:
            span.set_status(StatusCode.ERROR, str(e))
            span.record_exception(e)
            raise
        finally:
            duration_ms = (time.perf_counter() - start) * 1000
            span.set_attribute("llm.duration_ms", round(duration_ms, 1))


# ── External service call tracing ─────────────────────────────────────────────


@contextmanager
def trace_external_call(
    service: str,
    operation: str = "query",
    **attributes,
):
    """Context manager for tracing external service calls (GCP, K8s, GitLab).

    Usage:
        with trace_external_call("gcp_logging", operation="list_entries", project="my-proj"):
            entries = client.list_entries(filter_=query)
    """
    tracer = get_tracer()
    span_attrs = {
        "external.service": service,
        "external.operation": operation,
        **{f"external.{k}": str(v) for k, v in attributes.items()},
    }
    with tracer.start_as_current_span(
        f"external.{service}.{operation}",
        attributes=span_attrs,
    ) as span:
        start = time.perf_counter()
        try:
            yield span
            span.set_status(StatusCode.OK)
        except Exception as e:
            span.set_status(StatusCode.ERROR, str(e))
            span.record_exception(e)
            raise
        finally:
            duration_ms = (time.perf_counter() - start) * 1000
            span.set_attribute("external.duration_ms", round(duration_ms, 1))
