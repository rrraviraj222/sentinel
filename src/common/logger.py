import logging
import os
import sys
import json
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional, Dict, Any
from src.core.investigation_id import get_investigation_id

_correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")
_current_node: ContextVar[str] = ContextVar("current_node", default="")
_request_id: ContextVar[str] = ContextVar("request_id", default="")
_operation: ContextVar[str] = ContextVar("operation", default="")

DEBUG_MODE = os.getenv("RCA_DEBUG", "0") == "1"


class StructuredFormatter(logging.Formatter):

    def format(self, record):
        try:
            from src.security.credential_sanitizer import CredentialSanitizer
            msg = record.getMessage()
            msg = CredentialSanitizer.sanitize_message(msg)
        except Exception:
            msg = record.getMessage()
        
        log_entry = {
            "ts": datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3],
            "level": record.levelname,
            "node": _current_node.get("") or record.module,
            "msg": msg,
            "correlation_id": _correlation_id.get(""),
            "investigation_id": get_investigation_id(),
            "request_id": _request_id.get(""),
            "operation": _operation.get(""),
        }

        if record.exc_info and record.exc_info[0]:
            log_entry["error"] = str(record.exc_info[1])

        if DEBUG_MODE:
            log_entry["file"] = f"{record.filename}:{record.lineno}"

        return json.dumps(log_entry, default=str)


class SimpleFormatter(logging.Formatter):

    def format(self, record):
        try:
            from src.security.credential_sanitizer import CredentialSanitizer
            msg = record.getMessage()
            msg = CredentialSanitizer.sanitize_message(msg)
        except Exception:
            msg = record.getMessage()
        
        node = _current_node.get("")
        prefix = f"[{node}]" if node else f"[{record.module}]"
        inv_id = get_investigation_id()
        inv_suffix = f" [inv:{inv_id}]" if inv_id else ""
        return f"{record.levelname[0]} {prefix}{inv_suffix} {msg}"


class InvestigationFileHandler(RotatingFileHandler):
    """File handler that routes logs to investigation-specific files."""
    
    def __init__(self):
        # Don't call super().__init__() because we don't have a fixed filename
        # Instead manually initialize required attributes
        logging.Handler.__init__(self)
        self.filters = []  # Initialize filters list
        self.formatter = None
        self.stream = None  # Add stream attribute to prevent AttributeError in close()
        self._inv_handlers: Dict[str, RotatingFileHandler] = {}

    def emit(self, record):
        """Emit to investigation-specific file."""
        try:
            inv_id = get_investigation_id()
            if not inv_id:
                return
            
            if inv_id not in self._inv_handlers:
                inv_log_dir = Path("logs/app")
                inv_log_dir.mkdir(parents=True, exist_ok=True)
                inv_log_file = inv_log_dir / f"{inv_id}.log"
                
                handler = RotatingFileHandler(
                    inv_log_file,
                    maxBytes=20 * 1024 * 1024,
                    backupCount=3,
                    encoding="utf-8",
                )
                handler.setFormatter(self.formatter)
                self._inv_handlers[inv_id] = handler
            
            handler = self._inv_handlers[inv_id]
            handler.emit(record)
        except Exception:
            self.handleError(record)

    def close(self):
        """Close all investigation handlers."""
        try:
            for handler in self._inv_handlers.values():
                handler.close()
            self._inv_handlers.clear()
        except Exception:
            pass
        logging.Handler.close(self)  # Call Handler.close directly, not RotatingFileHandler.close


def setup_logger(name: str = "rca", json_output: bool = False) -> logging.Logger:
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    level = logging.DEBUG if DEBUG_MODE else logging.INFO
    logger.setLevel(level)

    formatter = StructuredFormatter() if (json_output or os.getenv("RCA_LOG_JSON", "0") == "1") else SimpleFormatter()

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    log_dir = Path("logs/app")
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        log_dir / "rca.log",
        maxBytes=20 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(SimpleFormatter())
    logger.addHandler(file_handler)

    inv_handler = InvestigationFileHandler()
    inv_handler.setLevel(level)
    inv_handler.setFormatter(SimpleFormatter())
    logger.addHandler(inv_handler)

    logger.propagate = False
    return logger


def get_logger(name: str = "rca") -> logging.Logger:
    return setup_logger(name)


def set_correlation_id(cid: str) -> None:
    _correlation_id.set(cid)


def get_correlation_id() -> str:
    return _correlation_id.get("")


def set_current_node(node_name: str) -> None:
    _current_node.set(node_name)


def set_request_id(req_id: str) -> None:
    """Set request ID for distributed tracing."""
    _request_id.set(req_id)


def get_request_id() -> str:
    """Get current request ID."""
    return _request_id.get("")


def set_operation(op_name: str) -> None:
    """Set operation name for structured logging."""
    _operation.set(op_name)


def get_operation() -> str:
    """Get current operation name."""
    return _operation.get("")


class LogContext:
    """Lightweight context for structured logging integration."""
    def __init__(
        self,
        request_id: Optional[str] = None,
        operation: Optional[str] = None,
        service: Optional[str] = None,
        component: Optional[str] = None,
    ):
        self.request_id = request_id or get_request_id()
        self.operation = operation or get_operation()
        self.service = service
        self.component = component
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict for logging."""
        return {
            k: v for k, v in {
                "request_id": self.request_id,
                "operation": self.operation,
                "service": self.service,
                "component": self.component,
            }.items() if v
        }


def with_request_id(req_id: str):
    """Decorator to set request ID for a function."""
    def decorator(func):
        def wrapper(*args, **kwargs):
            old_id = _request_id.get("")
            _request_id.set(req_id)
            try:
                return func(*args, **kwargs)
            finally:
                _request_id.set(old_id)
        return wrapper
    return decorator


def with_operation(op_name: str):
    """Decorator to set operation name for a function."""
    def decorator(func):
        def wrapper(*args, **kwargs):
            old_op = _operation.get("")
            _operation.set(op_name)
            try:
                return func(*args, **kwargs)
            finally:
                _operation.set(old_op)
        return wrapper
    return decorator
