"""
Observability package — OpenTelemetry + GCP integration.

Quick usage:
    from src.observability import trace_investigation, trace_node, trace_llm_call, trace_external_call
"""

try:
    from src.observability.otel_middleware import (
        trace_investigation,
        trace_node,
        trace_llm_call,
        trace_external_call,
    )
    from src.observability.otel_metrics import (
        record_investigation_duration,
        record_node_duration,
        increment_llm_call,
        investigation_started,
        investigation_finished,
    )
except ImportError:
    # OTel packages not installed — provide no-op fallbacks
    from contextlib import contextmanager

    @contextmanager
    def trace_investigation(*args, **kwargs):
        yield None

    def trace_node(name):
        def decorator(func):
            return func
        return decorator

    @contextmanager
    def trace_llm_call(*args, **kwargs):
        yield None

    @contextmanager
    def trace_external_call(*args, **kwargs):
        yield None

    def record_investigation_duration(*a, **kw): pass
    def record_node_duration(*a, **kw): pass
    def increment_llm_call(*a, **kw): pass
    def investigation_started(*a, **kw): pass
    def investigation_finished(*a, **kw): pass

__all__ = [
    "trace_investigation",
    "trace_node",
    "trace_llm_call",
    "trace_external_call",
    "record_investigation_duration",
    "record_node_duration",
    "increment_llm_call",
    "investigation_started",
    "investigation_finished",
]

# Investigation trace logger (human-readable trace files)
from src.observability.investigation_trace import get_trace, InvestigationTrace  # noqa: F401, E402
