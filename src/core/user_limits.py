"""
Per-User Concurrency Limits
=============================
Prevents one user from consuming all Bedrock/GCP quota.
Thread-safe semaphore-based limiting per user_id.
"""

import threading
import time
from collections import defaultdict
from src.common.logger import get_logger

logger = get_logger()

# Limits
_MAX_INVESTIGATIONS_PER_USER = 2
_MAX_BEDROCK_PER_USER = 3
_MAX_GCP_PER_USER = 5
_MAX_GLOBAL_INVESTIGATIONS = 6

# Per-user semaphores
_lock = threading.Lock()
_user_investigations: dict[str, threading.Semaphore] = {}
_user_bedrock: dict[str, threading.Semaphore] = {}
_user_gcp: dict[str, threading.Semaphore] = {}
_global_investigations = threading.Semaphore(_MAX_GLOBAL_INVESTIGATIONS)


def _get_semaphore(store: dict, user_id: str, limit: int) -> threading.Semaphore:
    with _lock:
        if user_id not in store:
            store[user_id] = threading.Semaphore(limit)
        return store[user_id]


def acquire_investigation(user_id: str, timeout: float = 60.0) -> bool:
    """Acquire investigation slot. Returns False if user at limit."""
    sem = _get_semaphore(_user_investigations, user_id, _MAX_INVESTIGATIONS_PER_USER)
    acquired = sem.acquire(timeout=timeout)
    if not acquired:
        logger.warning(f"[user_limits] user={user_id} blocked — max investigations reached")
    global_ok = _global_investigations.acquire(timeout=timeout)
    if not global_ok:
        sem.release()
        logger.warning(f"[user_limits] global investigation limit reached")
        return False
    return acquired


def release_investigation(user_id: str):
    """Release investigation slot."""
    sem = _get_semaphore(_user_investigations, user_id, _MAX_INVESTIGATIONS_PER_USER)
    sem.release()
    _global_investigations.release()


def acquire_bedrock(user_id: str, timeout: float = 30.0) -> bool:
    sem = _get_semaphore(_user_bedrock, user_id, _MAX_BEDROCK_PER_USER)
    return sem.acquire(timeout=timeout)


def release_bedrock(user_id: str):
    sem = _get_semaphore(_user_bedrock, user_id, _MAX_BEDROCK_PER_USER)
    sem.release()


def acquire_gcp(user_id: str, timeout: float = 30.0) -> bool:
    sem = _get_semaphore(_user_gcp, user_id, _MAX_GCP_PER_USER)
    return sem.acquire(timeout=timeout)


def release_gcp(user_id: str):
    sem = _get_semaphore(_user_gcp, user_id, _MAX_GCP_PER_USER)
    sem.release()
