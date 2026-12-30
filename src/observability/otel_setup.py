"""
OpenTelemetry Setup — OTLP Exporter to Sidecar Collector
==========================================================
Initializes TracerProvider + MeterProvider that export via OTLP to
a local OTel Collector sidecar (localhost:4318), which then routes:
- Traces → central collector (otel-traces.monitoring.example.com)
- Metrics → Prometheus (scraped from collector's :8889 endpoint)

This follows the same pattern as analytics-service-backend.

Usage:
    from src.observability.otel_setup import init_otel, get_tracer, get_meter

    init_otel()  # Call once at app startup
    tracer = get_tracer()
    meter = get_meter()
"""

from __future__ import annotations

import os
import logging

from opentelemetry import trace, metrics
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader  # type: ignore[import-untyped]
from opentelemetry.sdk.resources import Resource
from opentelemetry.semconv.resource import ResourceAttributes

logger = logging.getLogger("rca")

_initialized = False
SERVICE_NAME = "sentinel-rca"


def _build_resource() -> Resource:
    """Build OTel resource with service metadata."""
    return Resource.create({
        ResourceAttributes.SERVICE_NAME: os.getenv("OTEL_SERVICE_NAME", SERVICE_NAME),
        ResourceAttributes.SERVICE_VERSION: os.getenv("APP_VERSION", "dev"),
        ResourceAttributes.DEPLOYMENT_ENVIRONMENT: os.getenv("ENV", "development"),
        "service.namespace": os.getenv("DEFAULT_NAMESPACE", "sentinel"),
    })


def init_otel(force: bool = False) -> None:
    """Initialize OpenTelemetry with OTLP exporters to sidecar collector.

    Safe to call multiple times — only initializes once unless force=True.
    Respects OTEL_ENABLED env var (default: false locally, true in prod).
    Falls back to console exporter if OTLP libraries are unavailable.
    """
    global _initialized
    if _initialized and not force:
        return

    if os.getenv("OTEL_ENABLED", "false").lower() not in ("1", "true", "yes"):
        logger.info("[otel] Disabled via OTEL_ENABLED env var")
        _initialized = True
        return

    _initialized = True
    resource = _build_resource()
    otlp_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")

    # ── Tracing ───────────────────────────────────────────────────────────────
    tracer_provider = TracerProvider(resource=resource)

    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        span_exporter = OTLPSpanExporter(endpoint=f"{otlp_endpoint}/v1/traces")
        tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
        logger.info(f"[otel] OTLP trace exporter initialized (endpoint={otlp_endpoint})")
    except Exception as e:
        logger.warning(f"[otel] OTLP trace exporter unavailable ({e}), using console fallback")
        from opentelemetry.sdk.trace.export import ConsoleSpanExporter
        tracer_provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    trace.set_tracer_provider(tracer_provider)

    # ── Metrics ───────────────────────────────────────────────────────────────
    try:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        metric_exporter = OTLPMetricExporter(endpoint=f"{otlp_endpoint}/v1/metrics")
        reader = PeriodicExportingMetricReader(metric_exporter, export_interval_millis=60000)
        logger.info(f"[otel] OTLP metric exporter initialized (endpoint={otlp_endpoint})")
    except Exception as e:
        logger.warning(f"[otel] OTLP metric exporter unavailable ({e}), using console fallback")
        from opentelemetry.sdk.metrics.export import ConsoleMetricExporter  # type: ignore[import-untyped]
        reader = PeriodicExportingMetricReader(ConsoleMetricExporter(), export_interval_millis=60000)

    meter_provider = MeterProvider(resource=resource, metric_readers=[reader])
    metrics.set_meter_provider(meter_provider)

    logger.info("[otel] OpenTelemetry initialized successfully")


def get_tracer(name: str = SERVICE_NAME) -> trace.Tracer:
    """Get the global tracer. Initializes OTel if not already done."""
    if not _initialized:
        init_otel()
    return trace.get_tracer(name)


def get_meter(name: str = SERVICE_NAME) -> metrics.Meter:
    """Get the global meter. Initializes OTel if not already done."""
    if not _initialized:
        init_otel()
    return metrics.get_meter(name)


def shutdown() -> None:
    """Flush and shutdown exporters. Call on app exit."""
    provider = trace.get_tracer_provider()
    if hasattr(provider, "shutdown"):
        provider.shutdown()
    meter_provider = metrics.get_meter_provider()
    if hasattr(meter_provider, "shutdown"):
        meter_provider.shutdown()
