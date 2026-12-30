"""GitLab Pipeline API client.

Fetches pipeline metadata, jobs, logs, and history.
Uses caching for immutable data (completed pipelines/jobs).
Uses existing GitLab auth and retry patterns.
"""

import requests
from datetime import datetime, timezone
from urllib.parse import quote
from typing import Optional

from src.common.logger import get_logger
from src.common.error_handling import handle_gitlab_error
from src.core.config import resolve_gitlab_token
from src.integrations.resilience import with_retry
from src.intelligence.pipeline import cache

logger = get_logger()

# Maximum log bytes to fetch (50KB — assertions are always at the end)
MAX_LOG_BYTES = 50 * 1024

GITLAB_API_BASE = "https://gitlab.com/api/v4"


def _headers(project_path: str = "") -> dict:
    """Get auth headers for GitLab API."""
    repo_url = f"https://gitlab.com/{project_path}" if project_path else ""
    return {"PRIVATE-TOKEN": resolve_gitlab_token(repo_url)}


def _project_id(project_path: str) -> str:
    """URL-encode a project path for the GitLab API."""
    return quote(project_path, safe="")


# ── Pipeline Info ──────────────────────────────────────────────────────────────


@with_retry(max_attempts=3, timeout=15.0)
def _fetch_pipeline_info_raw(project_path: str, pipeline_id: int) -> requests.Response:
    """Raw API call to fetch pipeline info."""
    pid = _project_id(project_path)
    url = f"{GITLAB_API_BASE}/projects/{pid}/pipelines/{pipeline_id}"
    return requests.get(url, headers=_headers(project_path), timeout=10)


def fetch_pipeline_info(project_path: str, pipeline_id: int) -> Optional[dict]:
    """Fetch pipeline metadata. Returns cached if available.

    Returns: {id, status, ref, sha, created_at, updated_at, web_url, source, ...}
    """
    # Check cache first
    cached = cache.get_pipeline_info(project_path, pipeline_id)
    if cached:
        logger.info(f"[pipeline_client] cache hit: pipeline_info {project_path}#{pipeline_id}")
        return cached

    try:
        resp = _fetch_pipeline_info_raw(project_path, pipeline_id)
        if resp.status_code != 200:
            error_ctx = handle_gitlab_error(
                Exception(f"HTTP {resp.status_code}"),
                f"Fetching pipeline {pipeline_id} in {project_path}"
            )
            logger.error(f"[pipeline_client] {error_ctx.message}")
            return None

        data = resp.json()

        # Cache if pipeline is in a terminal state
        if data.get("status") in ("success", "failed", "canceled", "skipped"):
            cache.set_pipeline_info(project_path, pipeline_id, data)

        return data

    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Fetching pipeline {pipeline_id}")
        logger.error(f"[pipeline_client] {error_ctx.message}")
        return None


# ── Pipeline Jobs ──────────────────────────────────────────────────────────────


@with_retry(max_attempts=3, timeout=15.0)
def _fetch_pipeline_jobs_raw(project_path: str, pipeline_id: int) -> requests.Response:
    """Raw API call to fetch pipeline jobs."""
    pid = _project_id(project_path)
    url = f"{GITLAB_API_BASE}/projects/{pid}/pipelines/{pipeline_id}/jobs?per_page=100"
    return requests.get(url, headers=_headers(project_path), timeout=10)


def fetch_pipeline_jobs(project_path: str, pipeline_id: int) -> list[dict]:
    """Fetch all jobs for a pipeline (regular + bridge/trigger jobs). Returns cached if available.

    Returns: [{id, name, status, stage, duration, started_at, finished_at, ...}]
    """
    cached = cache.get_pipeline_jobs(project_path, pipeline_id)
    if cached:
        logger.info(f"[pipeline_client] cache hit: pipeline_jobs {project_path}#{pipeline_id}")
        return cached

    try:
        resp = _fetch_pipeline_jobs_raw(project_path, pipeline_id)
        if resp.status_code != 200:
            error_ctx = handle_gitlab_error(
                Exception(f"HTTP {resp.status_code}"),
                f"Fetching jobs for pipeline {pipeline_id}"
            )
            logger.error(f"[pipeline_client] {error_ctx.message}")
            return []

        jobs = resp.json()

        # Also fetch bridge/trigger jobs (downstream pipeline triggers)
        bridges = _fetch_pipeline_bridges(project_path, pipeline_id)
        if bridges:
            jobs.extend(bridges)

        # Cache if all jobs are in terminal state
        all_terminal = all(
            j.get("status") in ("success", "failed", "canceled", "skipped", "manual")
            for j in jobs
        )
        if all_terminal:
            cache.set_pipeline_jobs(project_path, pipeline_id, jobs)

        return jobs

    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Fetching jobs for pipeline {pipeline_id}")
        logger.error(f"[pipeline_client] {error_ctx.message}")
        return []


def _fetch_pipeline_bridges(project_path: str, pipeline_id: int) -> list[dict]:
    """Fetch bridge/trigger jobs for a pipeline (downstream pipeline triggers)."""
    try:
        pid = _project_id(project_path)
        url = f"{GITLAB_API_BASE}/projects/{pid}/pipelines/{pipeline_id}/bridges?per_page=50"
        resp = requests.get(url, headers=_headers(project_path), timeout=10)
        if resp.status_code == 200:
            bridges = resp.json()
            # Normalize bridge jobs to look like regular jobs
            for b in bridges:
                b["_is_bridge"] = True
            return bridges
        return []
    except Exception:
        return []


# ── Job Log ────────────────────────────────────────────────────────────────────


@with_retry(max_attempts=2, timeout=30.0)
def _fetch_job_log_raw(project_path: str, job_id: int) -> requests.Response:
    """Raw API call to fetch job log (trace)."""
    pid = _project_id(project_path)
    url = f"{GITLAB_API_BASE}/projects/{pid}/jobs/{job_id}/trace"
    return requests.get(url, headers=_headers(project_path), timeout=25)


def fetch_job_log(project_path: str, job_id: int) -> Optional[str]:
    """Fetch job log content. Returns last 50KB (assertions are at the end).

    NOT cached — logs can be large and are fetched once per investigation.
    """
    try:
        resp = _fetch_job_log_raw(project_path, job_id)
        if resp.status_code != 200:
            error_ctx = handle_gitlab_error(
                Exception(f"HTTP {resp.status_code}"),
                f"Fetching log for job {job_id}"
            )
            logger.error(f"[pipeline_client] {error_ctx.message}")
            return None

        raw = resp.text
        # Truncate to last 50KB
        if len(raw.encode("utf-8", errors="replace")) > MAX_LOG_BYTES:
            encoded = raw.encode("utf-8", errors="replace")
            truncated = encoded[-MAX_LOG_BYTES:]
            first_newline = truncated.find(b"\n")
            if first_newline > 0:
                truncated = truncated[first_newline + 1:]
            raw = truncated.decode("utf-8", errors="replace")

        return raw

    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Fetching log for job {job_id}")
        logger.error(f"[pipeline_client] {error_ctx.message}")
        return None


# ── Pipeline History ───────────────────────────────────────────────────────────


@with_retry(max_attempts=2, timeout=15.0)
def _fetch_pipeline_history_raw(project_path: str, ref: str, limit: int = 5) -> requests.Response:
    """Raw API call to fetch recent pipeline runs for a branch."""
    pid = _project_id(project_path)
    url = (
        f"{GITLAB_API_BASE}/projects/{pid}/pipelines"
        f"?ref={quote(ref, safe='')}&per_page={limit}&order_by=id&sort=desc"
    )
    return requests.get(url, headers=_headers(project_path), timeout=10)


def fetch_pipeline_history(project_path: str, ref: str, limit: int = 10) -> list[dict]:
    """Fetch recent pipeline runs for regression detection.

    Returns: [{id, status, ref, sha, created_at, source, ...}]
    """
    cached = cache.get_pipeline_history(project_path, ref)
    if cached:
        logger.info(f"[pipeline_client] cache hit: pipeline_history {project_path}@{ref}")
        return cached

    try:
        resp = _fetch_pipeline_history_raw(project_path, ref, limit)
        if resp.status_code != 200:
            error_ctx = handle_gitlab_error(
                Exception(f"HTTP {resp.status_code}"),
                f"Fetching pipeline history for {project_path}@{ref}"
            )
            logger.error(f"[pipeline_client] {error_ctx.message}")
            return []

        history = resp.json()
        cache.set_pipeline_history(project_path, ref, history)
        return history

    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Fetching pipeline history for {ref}")
        logger.error(f"[pipeline_client] {error_ctx.message}")
        return []


# ── Utility ────────────────────────────────────────────────────────────────────


def get_pipeline_age_days(pipeline_info: dict) -> int:
    """Calculate how many days old a pipeline is."""
    created_at = pipeline_info.get("created_at", "")
    if not created_at:
        return 0
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        age = datetime.now(timezone.utc) - created
        return age.days
    except (ValueError, TypeError):
        return 0


def should_attempt_trace_investigation(pipeline_info: dict) -> bool:
    """Check if pipeline is within GCP trace retention window (30 days)."""
    age_days = get_pipeline_age_days(pipeline_info)
    if age_days > 30:
        logger.warning(
            f"[pipeline_client] Pipeline is {age_days} days old — "
            "exceeds GCP trace retention (30 days). Skipping trace path."
        )
        return False
    return True


def get_failed_jobs(jobs: list[dict]) -> list[dict]:
    """Filter to only failed jobs."""
    return [j for j in jobs if j.get("status") == "failed"]
