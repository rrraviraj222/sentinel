import time
import logging
from functools import wraps
from typing import Callable, Any, Optional
from enum import Enum
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


class CircuitState(Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 5, recovery_timeout: int = 60):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failure_count = 0
        self.last_failure_time: Optional[datetime] = None
        self.state = CircuitState.CLOSED

    def call(self, func: Callable, *args, **kwargs) -> Any:
        if self.state == CircuitState.OPEN:
            if self._should_attempt_reset():
                self.state = CircuitState.HALF_OPEN
                logger.info(f"Circuit breaker entering HALF_OPEN state")
            else:
                raise Exception(f"Circuit breaker is OPEN. Service unavailable.")

        try:
            result = func(*args, **kwargs)
            self._on_success()
            return result
        except Exception as e:
            self._on_failure()
            raise

    def _on_success(self):
        self.failure_count = 0
        if self.state == CircuitState.HALF_OPEN:
            self.state = CircuitState.CLOSED
            logger.info(f"Circuit breaker CLOSED after successful call")

    def _on_failure(self):
        self.failure_count += 1
        self.last_failure_time = datetime.now()
        logger.warning(f"Circuit breaker failure count: {self.failure_count}/{self.failure_threshold}")
        
        if self.failure_count >= self.failure_threshold:
            self.state = CircuitState.OPEN
            logger.error(f"Circuit breaker OPEN after {self.failure_count} failures")

    def _should_attempt_reset(self) -> bool:
        if not self.last_failure_time:
            return False
        elapsed = (datetime.now() - self.last_failure_time).total_seconds()
        return elapsed >= self.recovery_timeout

    def reset(self):
        self.failure_count = 0
        self.last_failure_time = None
        self.state = CircuitState.CLOSED
        logger.info("Circuit breaker reset to CLOSED state")


class RetryConfig:
    def __init__(
        self,
        max_attempts: int = 3,
        initial_delay: float = 1.0,
        max_delay: float = 30.0,
        backoff_multiplier: float = 2.0,
        timeout: Optional[float] = None,
        retryable_exceptions: tuple = (Exception,),
    ):
        self.max_attempts = max_attempts
        self.initial_delay = initial_delay
        self.max_delay = max_delay
        self.backoff_multiplier = backoff_multiplier
        self.timeout = timeout
        self.retryable_exceptions = retryable_exceptions

    def get_delay(self, attempt: int) -> float:
        delay = self.initial_delay * (self.backoff_multiplier ** (attempt - 1))
        return min(delay, self.max_delay)


class RetryableCall:
    def __init__(self, config: RetryConfig):
        self.config = config

    def execute(self, func: Callable, *args, **kwargs) -> Any:
        last_exception = None
        
        for attempt in range(1, self.config.max_attempts + 1):
            try:
                logger.debug(f"Attempt {attempt}/{self.config.max_attempts} for {func.__name__}")
                
                if self.config.timeout:
                    result = self._call_with_timeout(func, self.config.timeout, *args, **kwargs)
                else:
                    result = func(*args, **kwargs)
                
                logger.debug(f"Success on attempt {attempt}")
                return result
            
            except self.config.retryable_exceptions as e:
                last_exception = e
                logger.warning(f"Attempt {attempt} failed: {str(e)[:100]}")
                
                if attempt < self.config.max_attempts:
                    delay = self.config.get_delay(attempt)
                    logger.info(f"Retrying in {delay:.1f}s...")
                    time.sleep(delay)
            
            except Exception as e:
                logger.error(f"Non-retryable exception: {str(e)[:100]}")
                raise
        
        raise Exception(f"Failed after {self.config.max_attempts} attempts: {str(last_exception)}")

    @staticmethod
    def _call_with_timeout(func: Callable, timeout: float, *args, **kwargs) -> Any:
        import signal
        import threading
        import platform
        
        # signal.alarm only works in the main thread of the main interpreter.
        # Streamlit, LangGraph, and most frameworks run in worker threads.
        # Always use threaded timeout — it works everywhere.
        is_main_thread = threading.current_thread() is threading.main_thread()
        can_use_signal = (
            platform.system() != "Windows"
            and hasattr(signal, "SIGALRM")
            and is_main_thread
        )
        
        if not can_use_signal:
            return RetryableCall._call_with_timeout_threaded(func, timeout, *args, **kwargs)
        
        def timeout_handler(signum, frame):
            raise TimeoutError(f"Function call exceeded {timeout}s timeout")
        
        old_handler = signal.signal(signal.SIGALRM, timeout_handler)
        signal.alarm(int(timeout))
        
        try:
            result = func(*args, **kwargs)
            signal.alarm(0)
            return result
        finally:
            signal.signal(signal.SIGALRM, old_handler)
            signal.alarm(0)
    
    @staticmethod
    def _call_with_timeout_threaded(func: Callable, timeout: float, *args, **kwargs) -> Any:
        """Windows-compatible timeout using threading instead of signals."""
        import threading
        
        result = [None]
        exception = [None]
        
        def target():
            try:
                result[0] = func(*args, **kwargs)
            except Exception as e:
                exception[0] = e
        
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        thread.join(timeout)
        
        if thread.is_alive():
            raise TimeoutError(f"Function call exceeded {timeout}s timeout")
        
        if exception[0]:
            raise exception[0]
        
        return result[0]


def with_circuit_breaker(failure_threshold: int = 5, recovery_timeout: int = 60):
    breaker = CircuitBreaker(failure_threshold, recovery_timeout)
    
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            return breaker.call(func, *args, **kwargs)
        return wrapper
    
    return decorator


def with_retry(
    max_attempts: int = 3,
    initial_delay: float = 1.0,
    timeout: Optional[float] = None,
    retryable_exceptions: tuple = (Exception,),
):
    config = RetryConfig(
        max_attempts=max_attempts,
        initial_delay=initial_delay,
        timeout=timeout,
        retryable_exceptions=retryable_exceptions,
    )
    retrier = RetryableCall(config)
    
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            return retrier.execute(func, *args, **kwargs)
        return wrapper
    
    return decorator
