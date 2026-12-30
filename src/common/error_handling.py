from dataclasses import dataclass
from enum import Enum
from typing import Optional, Callable, Any
import logging

logger = logging.getLogger(__name__)


class ErrorSeverity(Enum):
    FATAL = "fatal"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class ErrorRecoverability(Enum):
    NOT_RECOVERABLE = "not_recoverable"
    RETRYABLE = "retryable"
    FALLBACK_AVAILABLE = "fallback_available"
    DEGRADED_MODE = "degraded_mode"


@dataclass
class ErrorContext:
    error_type: str
    message: str
    severity: ErrorSeverity
    recoverability: ErrorRecoverability
    recommended_action: str
    component: str = ""
    user_message: str = ""
    details: dict = None

    def __post_init__(self):
        if self.details is None:
            self.details = {}

    def to_dict(self) -> dict:
        return {
            "error_type": self.error_type,
            "message": self.message,
            "severity": self.severity.value,
            "recoverability": self.recoverability.value,
            "recommended_action": self.recommended_action,
            "component": self.component,
            "user_message": self.user_message,
            "details": self.details,
        }


class RCAError(Exception):
    def __init__(self, context: ErrorContext):
        self.context = context
        super().__init__(context.message)


class GCPNodeError(RCAError):
    pass


class K8sNodeError(RCAError):
    pass


class AuthenticationError(RCAError):
    pass


class ValidationError(RCAError):
    pass


class TimeoutError(RCAError):
    pass


class PermissionError(RCAError):
    pass


class ServiceUnavailableError(RCAError):
    pass


class GitLabError(RCAError):
    """GitLab API and repository access errors."""
    pass


class KnowledgeError(RCAError):
    """Knowledge graph and knowledge agent errors."""
    pass


def handle_gcp_error(error: Exception, context: str = "") -> ErrorContext:
    msg = str(error).lower()
    
    if "timeout" in msg or "deadline exceeded" in msg:
        return ErrorContext(
            error_type="timeout",
            message=f"GCP query timeout: {str(error)[:100]}",
            severity=ErrorSeverity.HIGH,
            recoverability=ErrorRecoverability.RETRYABLE,
            recommended_action="Retry with narrower time window or smaller result set",
            component="gcp_node",
            user_message="GCP query took too long. Trying with a smaller time range.",
            details={"context": context}
        )
    
    if "permission" in msg or "unauthorized" in msg or "forbidden" in msg:
        return ErrorContext(
            error_type="permission",
            message=f"No permission to access GCP resource: {str(error)[:100]}",
            severity=ErrorSeverity.FATAL,
            recoverability=ErrorRecoverability.NOT_RECOVERABLE,
            recommended_action="Check IAM permissions for the service account",
            component="gcp_node",
            user_message="Permission denied accessing GCP. Contact admin.",
            details={"context": context}
        )
    
    if "not found" in msg or "404" in msg:
        return ErrorContext(
            error_type="not_found",
            message=f"GCP resource not found: {str(error)[:100]}",
            severity=ErrorSeverity.MEDIUM,
            recoverability=ErrorRecoverability.FALLBACK_AVAILABLE,
            recommended_action="Check service name or GCP project ID configuration",
            component="gcp_node",
            user_message="Could not find the resource in GCP. Check the service name.",
            details={"context": context}
        )
    
    if "rate limit" in msg or "quota" in msg:
        return ErrorContext(
            error_type="rate_limit",
            message=f"GCP rate limit exceeded: {str(error)[:100]}",
            severity=ErrorSeverity.MEDIUM,
            recoverability=ErrorRecoverability.RETRYABLE,
            recommended_action="Retry in a few moments or reduce query scope",
            component="gcp_node",
            user_message="GCP rate limit reached. Retrying...",
            details={"context": context}
        )
    
    return ErrorContext(
        error_type="unknown",
        message=f"Unexpected GCP error: {str(error)[:100]}",
        severity=ErrorSeverity.HIGH,
        recoverability=ErrorRecoverability.DEGRADED_MODE,
        recommended_action="Check GCP credentials and service account permissions",
        component="gcp_node",
        user_message="Error accessing GCP. Service may be degraded.",
        details={"context": context, "full_error": str(error)}
    )


def handle_k8s_error(error: Exception, context: str = "") -> ErrorContext:
    msg = str(error).lower()
    
    if "connection refused" in msg or "connection reset" in msg:
        return ErrorContext(
            error_type="connection_error",
            message=f"Cannot connect to Kubernetes API: {str(error)[:100]}",
            severity=ErrorSeverity.FATAL,
            recoverability=ErrorRecoverability.NOT_RECOVERABLE,
            recommended_action="Run: aws eks update-kubeconfig --name <cluster> --region <region>",
            component="k8s_node",
            user_message="Cannot connect to Kubernetes cluster. Check kubeconfig.",
            details={"context": context}
        )
    
    if "401" in msg or "unauthorized" in msg:
        return ErrorContext(
            error_type="authentication_error",
            message=f"Kubernetes authentication failed: {str(error)[:100]}",
            severity=ErrorSeverity.FATAL,
            recoverability=ErrorRecoverability.RETRYABLE,
            recommended_action="Refresh credentials: gimme-aws-creds --profile bedrock",
            component="k8s_node",
            user_message="Authentication token expired. Refreshing...",
            details={"context": context}
        )
    
    if "forbidden" in msg or "403" in msg:
        return ErrorContext(
            error_type="permission_error",
            message=f"No permission to access Kubernetes resource: {str(error)[:100]}",
            severity=ErrorSeverity.FATAL,
            recoverability=ErrorRecoverability.NOT_RECOVERABLE,
            recommended_action="Check RBAC permissions for the user/service account",
            component="k8s_node",
            user_message="Permission denied. Contact cluster admin.",
            details={"context": context}
        )
    
    if "not found" in msg or "404" in msg:
        return ErrorContext(
            error_type="not_found",
            message=f"Kubernetes resource not found: {str(error)[:100]}",
            severity=ErrorSeverity.MEDIUM,
            recoverability=ErrorRecoverability.FALLBACK_AVAILABLE,
            recommended_action="Verify namespace and resource names exist",
            component="k8s_node",
            user_message="Resource not found in cluster.",
            details={"context": context}
        )
    
    return ErrorContext(
        error_type="unknown",
        message=f"Unexpected Kubernetes error: {str(error)[:100]}",
        severity=ErrorSeverity.HIGH,
        recoverability=ErrorRecoverability.DEGRADED_MODE,
        recommended_action="Check kubeconfig and cluster connectivity",
        component="k8s_node",
        user_message="Error accessing Kubernetes. Service may be degraded.",
        details={"context": context, "full_error": str(error)}
    )


def with_error_handling(default_return: Any = None, error_callback: Optional[Callable] = None):
    def decorator(func: Callable) -> Callable:
        def wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except RCAError as e:
                logger.error(f"{func.__name__} error: {e.context.message}")
                if error_callback:
                    error_callback(e.context)
                if default_return is not None:
                    return default_return
                raise
            except Exception as e:
                logger.error(f"{func.__name__} unexpected error: {str(e)[:100]}")
                if default_return is not None:
                    return default_return
                raise
        return wrapper
    return decorator


def handle_gitlab_error(error: Exception, context: str = "") -> ErrorContext:
    msg = str(error).lower()
    
    if "timeout" in msg:
        return ErrorContext(
            error_type="timeout",
            message=f"GitLab API timeout: {str(error)[:100]}",
            severity=ErrorSeverity.MEDIUM,
            recoverability=ErrorRecoverability.RETRYABLE,
            recommended_action="Retry the request, may be rate limited",
            component="gitlab_integration",
            user_message="GitLab request timed out. Retrying...",
            details={"context": context}
        )
    
    if "401" in msg or "unauthorized" in msg:
        return ErrorContext(
            error_type="authentication_error",
            message=f"GitLab authentication failed: {str(error)[:100]}",
            severity=ErrorSeverity.FATAL,
            recoverability=ErrorRecoverability.NOT_RECOVERABLE,
            recommended_action="Check GITLAB_TOKEN in .env file",
            component="gitlab_integration",
            user_message="GitLab token invalid or expired.",
            details={"context": context}
        )
    
    if "404" in msg or "not found" in msg:
        return ErrorContext(
            error_type="not_found",
            message=f"GitLab repository not found: {str(error)[:100]}",
            severity=ErrorSeverity.MEDIUM,
            recoverability=ErrorRecoverability.FALLBACK_AVAILABLE,
            recommended_action="Verify repository URL and access permissions",
            component="gitlab_integration",
            user_message="Repository not found on GitLab.",
            details={"context": context}
        )
    
    if "rate limit" in msg or "429" in msg:
        return ErrorContext(
            error_type="rate_limit",
            message=f"GitLab rate limit exceeded: {str(error)[:100]}",
            severity=ErrorSeverity.MEDIUM,
            recoverability=ErrorRecoverability.RETRYABLE,
            recommended_action="Wait and retry, or reduce number of concurrent requests",
            component="gitlab_integration",
            user_message="GitLab rate limit reached. Retrying later...",
            details={"context": context}
        )
    
    return ErrorContext(
        error_type="unknown",
        message=f"Unexpected GitLab error: {str(error)[:100]}",
        severity=ErrorSeverity.HIGH,
        recoverability=ErrorRecoverability.DEGRADED_MODE,
        recommended_action="Check GitLab connectivity and token validity",
        component="gitlab_integration",
        user_message="Error accessing GitLab. Service may be unavailable.",
        details={"context": context, "full_error": str(error)}
    )


def handle_knowledge_error(error: Exception, context: str = "") -> ErrorContext:
    msg = str(error).lower()
    
    if "timeout" in msg:
        return ErrorContext(
            error_type="timeout",
            message=f"Knowledge graph query timeout: {str(error)[:100]}",
            severity=ErrorSeverity.MEDIUM,
            recoverability=ErrorRecoverability.RETRYABLE,
            recommended_action="Retry with simplified query or smaller scope",
            component="knowledge_agent",
            user_message="Knowledge query took too long. Trying again...",
            details={"context": context}
        )
    
    if "not found" in msg or "empty" in msg:
        return ErrorContext(
            error_type="not_found",
            message=f"Knowledge not found: {str(error)[:100]}",
            severity=ErrorSeverity.LOW,
            recoverability=ErrorRecoverability.FALLBACK_AVAILABLE,
            recommended_action="Try a broader query or check if data is indexed",
            component="knowledge_agent",
            user_message="No matching knowledge found.",
            details={"context": context}
        )
    
    if "connection" in msg or "database" in msg:
        return ErrorContext(
            error_type="connection_error",
            message=f"Knowledge store connection error: {str(error)[:100]}",
            severity=ErrorSeverity.HIGH,
            recoverability=ErrorRecoverability.RETRYABLE,
            recommended_action="Check knowledge store (Neo4j/vector DB) connectivity",
            component="knowledge_agent",
            user_message="Knowledge store unavailable. Retrying...",
            details={"context": context}
        )
    
    return ErrorContext(
        error_type="unknown",
        message=f"Unexpected knowledge error: {str(error)[:100]}",
        severity=ErrorSeverity.MEDIUM,
        recoverability=ErrorRecoverability.DEGRADED_MODE,
        recommended_action="Check knowledge store and query validity",
        component="knowledge_agent",
        user_message="Error querying knowledge. Service may be degraded.",
        details={"context": context, "full_error": str(error)}
    )
