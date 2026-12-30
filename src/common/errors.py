"""
Unified Error Handling
=======================
Provides:
- Base node wrapper (never crashes graph)
- Retry-safe execution
- Error classification
- Graceful degradation
"""

import functools
import traceback
from typing import Callable, Any

from src.common.logger import get_logger, set_current_node, get_correlation_id
from src.common.timing import start_timer, stop_timer
from src.core.execution_events import emit_event

logger = get_logger()


class NodeError(Exception):
    """Base error for node failures."""

    def __init__(self, node_name: str, message: str, recoverable: bool = True):
        self.node_name = node_name
        self.recoverable = recoverable
        super().__init__(f"[{node_name}] {message}")


class LLMError(NodeError):
    """LLM call failure."""
    pass


class IntegrationError(NodeError):
    """External service failure (K8s, GCP, GitLab)."""
    pass


class TimeoutError(NodeError):
    """Operation timed out."""
    pass


def safe_node(
    node_name: str,
    fallback: dict = None,
    max_retries: int = 1,
):
    """Decorator that wraps a node function with safety guarantees.

    - Never crashes the graph
    - Logs errors with context
    - Records timing metrics
    - Supports retry
    - Returns fallback on failure

    Usage:
        @safe_node("my_node", fallback={"result": {}})
        def my_node(state):
            ...
    """

    def decorator(func: Callable) -> Callable:
        @functools.wraps(func)
        def wrapper(state, *args, **kwargs):
            set_current_node(node_name)
            cid = get_correlation_id()
            emit_event(node_name, "running", reason=f"Executing {node_name}")

            for attempt in range(max_retries + 1):
                timer_start = start_timer()

                try:
                    result = func(state, *args, **kwargs)
                    duration = stop_timer(node_name, timer_start, success=True)
                    emit_event(
                        node_name, "completed",
                        duration_ms=duration,
                        summary=_extract_summary(node_name, result),
                    )
                    return result if result is not None else {}

                except Exception as e:
                    is_last_attempt = attempt >= max_retries
                    error_msg = str(e)

                    duration = stop_timer(node_name, timer_start, success=False, error=error_msg)

                    if is_last_attempt:
                        logger.error(
                            f"FAILED after {attempt + 1} attempts: {error_msg}"
                        )
                        logger.warning(traceback.format_exc())

                        emit_event(
                            node_name, "failed",
                            duration_ms=duration,
                            summary=error_msg[:100],
                        )
                        return fallback if fallback is not None else {}
                    else:
                        logger.warning(
                            f"Attempt {attempt + 1} failed, retrying: {error_msg}"
                        )

            return fallback if fallback is not None else {}

        return wrapper

    return decorator


def _extract_summary(node_name: str, result: dict | None) -> str:
    """Extract a short summary from node result for the execution trace."""
    if not result or not isinstance(result, dict):
        return ""
    # Common patterns
    if "resolved_namespace" in result:
        return f"namespace={result['resolved_namespace']}"
    if "canonical_service_name" in result:
        return f"service={result['canonical_service_name']}"
    if "routing_mode" in result:
        domain = result.get('target_domain', '')
        return f"route={result['routing_mode']}/{domain}"
    if "rca_report" in result and result["rca_report"]:
        rca = result["rca_report"]
        return (rca.get("root_cause") or rca.get("probable_root_cause", ""))[:80]
    if "direct_answer" in result:
        return (result["direct_answer"] or "")[:80]
    # Findings
    for key in ("k8s_findings", "gcp_findings", "code_findings", "knowledge_findings"):
        if key in result and result[key]:
            findings = result[key]
            if isinstance(findings, dict):
                return f"{key}: {len(findings)} fields"
    if "completed_nodes" in result:
        return f"nodes={result['completed_nodes']}"
    return ""


def safe_call(func: Callable, *args, default: Any = None, **kwargs) -> Any:
    """Call a function safely, returning default on any exception.

    Usage:
        result = safe_call(risky_function, arg1, arg2, default=[])
    """
    try:
        return func(*args, **kwargs)
    except Exception as e:
        logger.warning(f"safe_call failed ({func.__name__}): {e}")
        return default


def classify_error(error: Exception) -> str:
    """Classify an error for routing decisions."""
    msg = str(error).lower()

    if "expired" in msg or "token" in msg:
        return "auth_expired"
    if "timeout" in msg or "timed out" in msg:
        return "timeout"
    if "connection" in msg or "refused" in msg:
        return "connection_failed"
    if "rate" in msg or "throttl" in msg:
        return "rate_limited"
    if "not found" in msg or "404" in msg:
        return "not_found"
    if "bedrock" in msg or "llm" in msg or "invoke" in msg:
        return "llm_failure"

    return "unknown"
