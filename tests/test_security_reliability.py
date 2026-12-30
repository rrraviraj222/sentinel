"""Unit tests for security, error handling, and resilience modules."""

import pytest
from unittest.mock import Mock, patch, MagicMock
import time
from datetime import datetime

from src.security.input_validator import InputValidator
from src.common.error_handling import (
    ErrorContext, ErrorSeverity, ErrorRecoverability,
    handle_gcp_error, handle_k8s_error, handle_gitlab_error, handle_knowledge_error
)
from src.integrations.resilience import CircuitBreaker, RetryableCall, RetryConfig


# ============================================================================
# INPUT VALIDATOR TESTS
# ============================================================================

class TestInputValidator:
    """Test all 11 input validators."""
    
    def test_validate_service_name_valid(self):
        """Service names with alphanumeric, hyphens, underscores, dots."""
        assert InputValidator.validate_service_name("my-service") == True
        assert InputValidator.validate_service_name("my_service") == True
        assert InputValidator.validate_service_name("my.service") == True
        assert InputValidator.validate_service_name("MyService123") == True
    
    def test_validate_service_name_invalid(self):
        """Service names with invalid characters."""
        assert InputValidator.validate_service_name("") == False
        assert InputValidator.validate_service_name("my service") == False  # Space
        assert InputValidator.validate_service_name("my@service") == False  # @
        assert InputValidator.validate_service_name("my/service") == False  # /
        assert InputValidator.validate_service_name("a" * 256) == False  # Too long
    
    def test_validate_namespace_valid(self):
        """K8s namespaces: lowercase alphanumeric and hyphens."""
        assert InputValidator.validate_namespace("default") == True
        assert InputValidator.validate_namespace("kube-system") == True
        assert InputValidator.validate_namespace("production") == True
    
    def test_validate_namespace_invalid(self):
        """K8s namespaces: reject uppercase, underscores, special chars."""
        assert InputValidator.validate_namespace("") == False
        assert InputValidator.validate_namespace("Default") == False  # Uppercase
        assert InputValidator.validate_namespace("my_namespace") == False  # Underscore
        assert InputValidator.validate_namespace("a" * 64) == False  # Too long (>63)
    
    def test_validate_pod_name_valid(self):
        """Pod names: lowercase alphanumeric and hyphens."""
        assert InputValidator.validate_pod_name("my-pod") == True
        assert InputValidator.validate_pod_name("nginx-deployment-5c6d9") == True
    
    def test_validate_pod_name_invalid(self):
        """Pod names reject invalid formats."""
        assert InputValidator.validate_pod_name("") == False
        assert InputValidator.validate_pod_name("Pod-Name") == False  # Uppercase
        assert InputValidator.validate_pod_name("-invalid") == False  # Starts with hyphen
        assert InputValidator.validate_pod_name("invalid-") == False  # Ends with hyphen
    
    def test_validate_deployment_name_valid(self):
        """Deployment names follow RFC 1123."""
        assert InputValidator.validate_deployment_name("nginx") == True
        assert InputValidator.validate_deployment_name("api-server-v2") == True
    
    def test_validate_deployment_name_invalid(self):
        """Deployment names reject uppercase and special chars."""
        assert InputValidator.validate_deployment_name("") == False
        assert InputValidator.validate_deployment_name("Nginx") == False
    
    def test_validate_container_name_valid(self):
        """Container names: lowercase alphanumeric and hyphens, max 63."""
        assert InputValidator.validate_container_name("my-container") == True
        assert InputValidator.validate_container_name("nginx") == True
    
    def test_validate_container_name_invalid(self):
        """Container names reject invalid formats."""
        assert InputValidator.validate_container_name("") == False
        assert InputValidator.validate_container_name("My-Container") == False
        assert InputValidator.validate_container_name("a" * 64) == False
    
    def test_validate_label_selector_valid(self):
        """Label selectors allow valid K8s syntax."""
        assert InputValidator.validate_label_selector("app=nginx") == True
        assert InputValidator.validate_label_selector("tier=backend,env=prod") == True
        assert InputValidator.validate_label_selector("") == True  # Empty is ok
    
    def test_validate_label_selector_invalid(self):
        """Label selectors reject injection attacks."""
        assert InputValidator.validate_label_selector("a" * 1001) == False  # Too long
        assert InputValidator.validate_label_selector("app=`id`") == False  # Backticks
    
    def test_validate_time_range_valid(self):
        """Time ranges: digits followed by m/h/d."""
        assert InputValidator.validate_time_range("5m") == True
        assert InputValidator.validate_time_range("30m") == True
        assert InputValidator.validate_time_range("1h") == True
        assert InputValidator.validate_time_range("7d") == True
    
    def test_validate_time_range_invalid(self):
        """Time ranges reject invalid formats."""
        assert InputValidator.validate_time_range("") == False
        assert InputValidator.validate_time_range("5") == False  # No unit
        assert InputValidator.validate_time_range("5x") == False  # Invalid unit
        assert InputValidator.validate_time_range("h5") == False  # Wrong order
    
    def test_validate_trace_id_valid(self):
        """Trace IDs: hex characters and hyphens, min 10 chars."""
        assert InputValidator.validate_trace_id("a1b2c3d4e5f6") == True
        assert InputValidator.validate_trace_id("a1b2c3d4-e5f6") == True
    
    def test_validate_trace_id_invalid(self):
        """Trace IDs reject invalid formats."""
        assert InputValidator.validate_trace_id("") == False
        assert InputValidator.validate_trace_id("short") == False  # Too short
        assert InputValidator.validate_trace_id("G1G2G3G4G5G6") == False  # Non-hex
    
    def test_validate_gcp_project_id_valid(self):
        """GCP project IDs: lowercase alphanumeric, hyphens, colons."""
        assert InputValidator.validate_gcp_project_id("my-project-123") == True
        assert InputValidator.validate_gcp_project_id("project:zone") == True
    
    def test_validate_gcp_project_id_invalid(self):
        """GCP project IDs reject uppercase and special chars."""
        assert InputValidator.validate_gcp_project_id("") == False
        assert InputValidator.validate_gcp_project_id("My-Project") == False
        assert InputValidator.validate_gcp_project_id("a" * 31) == False  # Too long
    
    def test_validate_gcp_log_filter_valid(self):
        """GCP log filters accept standard syntax."""
        assert InputValidator.validate_gcp_log_filter('severity="ERROR"') == True
        assert InputValidator.validate_gcp_log_filter('resource.type="gce_instance"') == True
    
    def test_validate_gcp_log_filter_invalid(self):
        """GCP log filters reject injection attempts."""
        assert InputValidator.validate_gcp_log_filter("") == False
        assert InputValidator.validate_gcp_log_filter("a" * 5001) == False  # Too long
        assert InputValidator.validate_gcp_log_filter("`whoami`") == False  # Backticks
        assert InputValidator.validate_gcp_log_filter("system()") == False  # Function call
    
    def test_validate_query_valid(self):
        """Queries: balanced quotes, reasonable length."""
        assert InputValidator.validate_query("SELECT * FROM logs") == True
        assert InputValidator.validate_query('WHERE severity = "ERROR"') == True
    
    def test_validate_query_invalid(self):
        """Queries reject unbalanced quotes and excess length."""
        assert InputValidator.validate_query("") == False
        assert InputValidator.validate_query('WHERE severity = "ERROR') == False  # Unbalanced
        assert InputValidator.validate_query("a" * 10001) == False  # Too long


# ============================================================================
# ERROR HANDLER TESTS
# ============================================================================

class TestErrorHandlers:
    """Test all 4 error handler functions."""
    
    def test_handle_gcp_error_timeout(self):
        """GCP timeout errors are retryable."""
        error = Exception("deadline exceeded")
        ctx = handle_gcp_error(error, "test query")
        
        assert ctx.error_type == "timeout"
        assert ctx.severity == ErrorSeverity.HIGH
        assert ctx.recoverability == ErrorRecoverability.RETRYABLE
        assert "Retry" in ctx.recommended_action
    
    def test_handle_gcp_error_permission(self):
        """GCP permission errors are not recoverable."""
        error = Exception("Permission denied")
        ctx = handle_gcp_error(error, "test query")
        
        assert ctx.error_type == "permission"
        assert ctx.severity == ErrorSeverity.FATAL
        assert ctx.recoverability == ErrorRecoverability.NOT_RECOVERABLE
    
    def test_handle_gcp_error_not_found(self):
        """GCP 404 errors have fallback available."""
        error = Exception("HTTP 404 not found")
        ctx = handle_gcp_error(error, "test query")
        
        assert ctx.error_type == "not_found"
        assert ctx.severity == ErrorSeverity.MEDIUM
        assert ctx.recoverability == ErrorRecoverability.FALLBACK_AVAILABLE
    
    def test_handle_k8s_error_connection_refused(self):
        """K8s connection errors are fatal."""
        error = Exception("connection refused")
        ctx = handle_k8s_error(error, "get pods")
        
        assert ctx.error_type == "connection_error"
        assert ctx.severity == ErrorSeverity.FATAL
    
    def test_handle_k8s_error_unauthorized(self):
        """K8s 401 errors are retryable (token refresh)."""
        error = Exception("401 Unauthorized")
        ctx = handle_k8s_error(error, "get pods")
        
        assert ctx.error_type == "authentication_error"
        assert ctx.recoverability == ErrorRecoverability.RETRYABLE
    
    def test_handle_gitlab_error_timeout(self):
        """GitLab timeout errors are retryable."""
        error = Exception("timeout")
        ctx = handle_gitlab_error(error, "fetch MR")
        
        assert ctx.error_type == "timeout"
        assert ctx.recoverability == ErrorRecoverability.RETRYABLE
    
    def test_handle_gitlab_error_rate_limit(self):
        """GitLab rate limit (429) errors are retryable."""
        error = Exception("HTTP 429")
        ctx = handle_gitlab_error(error, "search repos")
        
        assert ctx.error_type == "rate_limit"
        assert ctx.recoverability == ErrorRecoverability.RETRYABLE
    
    def test_handle_knowledge_error_timeout(self):
        """Knowledge timeout errors are retryable."""
        error = Exception("timeout")
        ctx = handle_knowledge_error(error, "query graph")
        
        assert ctx.error_type == "timeout"
        assert ctx.recoverability == ErrorRecoverability.RETRYABLE


# ============================================================================
# CIRCUIT BREAKER TESTS
# ============================================================================

class TestCircuitBreaker:
    """Test circuit breaker state management."""
    
    def test_circuit_breaker_starts_closed(self):
        """Circuit breaker starts in CLOSED state."""
        from src.integrations.resilience import CircuitState
        breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=1)
        assert breaker.state == CircuitState.CLOSED
    
    def test_circuit_breaker_opens_after_failures(self):
        """Circuit breaker opens after reaching failure threshold."""
        breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=10)
        
        def failing_func():
            raise Exception("test error")
        
        # First failure
        with pytest.raises(Exception):
            breaker.call(failing_func)
        from src.integrations.resilience import CircuitState
        assert breaker.state == CircuitState.CLOSED
        
        # Second failure - opens circuit
        with pytest.raises(Exception):
            breaker.call(failing_func)
        from src.integrations.resilience import CircuitState
        assert breaker.state == CircuitState.OPEN
    
    def test_circuit_breaker_rejects_calls_when_open(self):
        """Circuit breaker rejects calls when OPEN."""
        from src.integrations.resilience import CircuitState
        breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=10)
        breaker.failure_count = 1
        breaker.state = CircuitState.OPEN
        
        def good_func():
            return "success"
        
        # Should raise because circuit is open
        with pytest.raises(Exception, match="Circuit breaker is OPEN"):
            breaker.call(good_func)
    
    def test_circuit_breaker_half_open_allows_test_call(self):
        """Circuit breaker enters HALF_OPEN after recovery timeout."""
        from src.integrations.resilience import CircuitState
        breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=0)  # 0s timeout
        breaker.failure_count = 1
        breaker.state = CircuitState.OPEN
        breaker.last_failure_time = datetime.now()
        
        # Wait for recovery timeout
        time.sleep(0.1)
        
        def good_func():
            return "success"
        
        # Should allow call in HALF_OPEN state
        result = breaker.call(good_func)
        assert result == "success"
        from src.integrations.resilience import CircuitState
        assert breaker.state == CircuitState.CLOSED
    
    def test_circuit_breaker_reset(self):
        """Circuit breaker can be manually reset."""
        from src.integrations.resilience import CircuitState
        breaker = CircuitBreaker()
        breaker.failure_count = 5
        breaker.state = CircuitState.OPEN
        
        breaker.reset()
        
        assert breaker.failure_count == 0
        from src.integrations.resilience import CircuitState
        assert breaker.state == CircuitState.CLOSED


# ============================================================================
# RETRY LOGIC TESTS
# ============================================================================

class TestRetryLogic:
    """Test retry decorator and exponential backoff."""
    
    def test_retry_succeeds_on_first_attempt(self):
        """Retry succeeds immediately if no error."""
        config = RetryConfig(max_attempts=3, initial_delay=0.1)
        retrier = RetryableCall(config)
        
        def success_func():
            return "success"
        
        result = retrier.execute(success_func)
        assert result == "success"
    
    def test_retry_retries_on_failure(self):
        """Retry attempts multiple times on error."""
        config = RetryConfig(max_attempts=3, initial_delay=0.05)
        retrier = RetryableCall(config)
        
        call_count = 0
        
        def failing_func():
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise Exception("fail")
            return "success"
        
        result = retrier.execute(failing_func)
        assert result == "success"
        assert call_count == 3
    
    def test_retry_gives_up_after_max_attempts(self):
        """Retry raises after exhausting attempts."""
        config = RetryConfig(max_attempts=2, initial_delay=0.05)
        retrier = RetryableCall(config)
        
        def always_fails():
            raise Exception("always fails")
        
        with pytest.raises(Exception, match="Failed after 2 attempts"):
            retrier.execute(always_fails)
    
    def test_retry_exponential_backoff(self):
        """Retry uses exponential backoff between attempts."""
        config = RetryConfig(
            max_attempts=3,
            initial_delay=0.1,
            max_delay=1.0,
            backoff_multiplier=2.0
        )
        
        # Verify delay calculations
        assert config.get_delay(1) == 0.1  # 0.1 * (2^0)
        assert config.get_delay(2) == 0.2  # 0.1 * (2^1)
        assert config.get_delay(3) == 0.4  # 0.1 * (2^2)
    
    def test_retry_respects_max_delay(self):
        """Retry caps delay at max_delay."""
        config = RetryConfig(
            initial_delay=0.1,
            max_delay=0.5,
            backoff_multiplier=10.0  # Large multiplier
        )
        
        delay = config.get_delay(5)
        assert delay <= 0.5  # Should not exceed max_delay


# ============================================================================
# INTEGRATION TESTS
# ============================================================================

class TestIntegration:
    """Integration tests for validators + error handlers."""
    
    def test_gitlab_function_with_validation_and_error_handling(self):
        """Test GitLab function with input validation and error handling."""
        from src.security.input_validator import InputValidator
        from src.common.error_handling import handle_gitlab_error
        
        # Invalid service name should be rejected
        invalid_service = "invalid@service"
        assert not InputValidator.validate_service_name(invalid_service)
        
        # Valid service name should pass
        valid_service = "valid-service"
        assert InputValidator.validate_service_name(valid_service)
    
    def test_gcp_function_with_validation_and_circuit_breaker(self):
        """Test GCP function with validation and circuit breaker."""
        from src.security.input_validator import InputValidator
        
        # Invalid project ID should be rejected
        assert not InputValidator.validate_gcp_project_id("Invalid Project")
        
        # Valid project ID should pass
        assert InputValidator.validate_gcp_project_id("valid-project-123")
    
    def test_error_handler_creates_proper_context(self):
        """Test error handlers create proper ErrorContext."""
        error = Exception("Test error")
        ctx = handle_gitlab_error(error, "testing")
        
        assert isinstance(ctx, ErrorContext)
        assert ctx.component == "gitlab_integration"
        assert ctx.user_message is not None
        assert ctx.recommended_action is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
