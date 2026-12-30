"""Structured logging with request ID tracking and OpenTelemetry integration."""

import logging
import json
from datetime import datetime, timezone
from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any
from uuid import uuid4
from contextvars import ContextVar

# Context variable for storing request ID across async calls
_request_id_context: ContextVar[str] = ContextVar("request_id", default="")
_operation_context: ContextVar[str] = ContextVar("operation", default="")


@dataclass
class LogContext:
    """Context for structured logging."""
    request_id: str
    operation: str
    service: Optional[str] = None
    component: Optional[str] = None
    user_id: Optional[str] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary, excluding None values."""
        return {k: v for k, v in asdict(self).items() if v is not None}


class StructuredLogger:
    """Logger that outputs JSON with request ID tracking."""
    
    def __init__(self, name: str):
        self.logger = logging.getLogger(name)
        self._setup_json_handler()
    
    def _setup_json_handler(self):
        """Setup JSON formatter for structured logging."""
        if not self.logger.handlers:
            handler = logging.StreamHandler()
            formatter = logging.Formatter("%(message)s")
            handler.setFormatter(formatter)
            self.logger.addHandler(handler)
            self.logger.setLevel(logging.INFO)
    
    def _build_log_entry(
        self,
        level: str,
        message: str,
        context: Optional[LogContext] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """Build structured log entry."""
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": level,
            "message": message,
        }
        
        if context:
            entry.update(context.to_dict())
        else:
            entry["request_id"] = _request_id_context.get() or str(uuid4())
            entry["operation"] = _operation_context.get() or "unknown"
        
        entry.update(kwargs)
        return entry
    
    def info(self, message: str, context: Optional[LogContext] = None, **kwargs):
        """Log info level."""
        entry = self._build_log_entry("INFO", message, context, **kwargs)
        self.logger.info(json.dumps(entry))
    
    def warning(self, message: str, context: Optional[LogContext] = None, **kwargs):
        """Log warning level."""
        entry = self._build_log_entry("WARNING", message, context, **kwargs)
        self.logger.warning(json.dumps(entry))
    
    def error(self, message: str, context: Optional[LogContext] = None, **kwargs):
        """Log error level."""
        entry = self._build_log_entry("ERROR", message, context, **kwargs)
        self.logger.error(json.dumps(entry))
    
    def debug(self, message: str, context: Optional[LogContext] = None, **kwargs):
        """Log debug level."""
        entry = self._build_log_entry("DEBUG", message, context, **kwargs)
        self.logger.debug(json.dumps(entry))


class OpenTelemetryHooks:
    """Hooks for OpenTelemetry integration."""
    
    @staticmethod
    def start_span(operation_name: str, request_id: Optional[str] = None) -> LogContext:
        """Start a new span and return log context."""
        if not request_id:
            request_id = str(uuid4())
        
        _request_id_context.set(request_id)
        _operation_context.set(operation_name)
        
        return LogContext(
            request_id=request_id,
            operation=operation_name
        )
    
    @staticmethod
    def add_event(message: str, attributes: Optional[Dict[str, Any]] = None):
        """Add event to current span."""
        logger = logging.getLogger(__name__)
        event_data = {
            "event": message,
            "request_id": _request_id_context.get(),
            "operation": _operation_context.get(),
        }
        if attributes:
            event_data.update(attributes)
        logger.info(json.dumps(event_data))
    
    @staticmethod
    def record_exception(exception: Exception):
        """Record exception in current span."""
        logger = logging.getLogger(__name__)
        exc_data = {
            "exception": str(exception),
            "exception_type": type(exception).__name__,
            "request_id": _request_id_context.get(),
            "operation": _operation_context.get(),
        }
        logger.error(json.dumps(exc_data))
    
    @staticmethod
    def set_attribute(key: str, value: Any):
        """Set attribute on current span."""
        logger = logging.getLogger(__name__)
        logger.info(json.dumps({
            "attribute": key,
            "value": str(value),
            "request_id": _request_id_context.get(),
        }))


class CircuitBreakerMetrics:
    """Export circuit breaker state as metrics."""
    
    def __init__(self):
        self.logger = logging.getLogger(__name__)
        self.states: Dict[str, Dict[str, Any]] = {}
    
    def record_state_change(
        self,
        breaker_name: str,
        old_state: str,
        new_state: str,
        failure_count: int = 0
    ):
        """Record circuit breaker state change."""
        self.states[breaker_name] = {
            "state": new_state,
            "failure_count": failure_count,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        
        self.logger.info(json.dumps({
            "event": "circuit_breaker_state_change",
            "breaker": breaker_name,
            "old_state": old_state,
            "new_state": new_state,
            "failure_count": failure_count,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }))
    
    def get_metrics(self) -> Dict[str, Any]:
        """Get all circuit breaker metrics."""
        return {
            "circuit_breakers": self.states,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


# Global instances
_structured_logger: Optional[StructuredLogger] = None
_circuit_breaker_metrics: Optional[CircuitBreakerMetrics] = None


def get_structured_logger(name: str) -> StructuredLogger:
    """Get or create structured logger."""
    global _structured_logger
    if not _structured_logger:
        _structured_logger = StructuredLogger(name)
    return _structured_logger


def get_circuit_breaker_metrics() -> CircuitBreakerMetrics:
    """Get or create circuit breaker metrics."""
    global _circuit_breaker_metrics
    if not _circuit_breaker_metrics:
        _circuit_breaker_metrics = CircuitBreakerMetrics()
    return _circuit_breaker_metrics


# Usage example:
# from src.observability.structured_logger import get_structured_logger, OpenTelemetryHooks
#
# logger = get_structured_logger(__name__)
# context = OpenTelemetryHooks.start_span("search_gcp_logs", request_id="req-123")
#
# logger.info("Starting GCP query", context, project_id="my-project", time_range="1h")
# OpenTelemetryHooks.add_event("Query executed", {"entries_returned": 42})
# logger.info("Query complete", context, duration_ms=145)
