"""GitLab pipeline URL parser utility.

Extracts project_path and pipeline_id from full GitLab URLs or bare IDs.
Also handles job URLs — resolves the job back to its parent pipeline.
"""

import re
from typing import Optional, Tuple

from src.core.config import PIPELINE_DEFAULT_PROJECT

# Matches: https://gitlab.com/group/subgroup/project/-/pipelines/12345
GITLAB_PIPELINE_URL_PATTERN = re.compile(
    r"gitlab\.com/(.+?)/-/pipelines/(\d+)"
)

# Matches: https://gitlab.com/group/subgroup/project/-/jobs/12345
GITLAB_JOB_URL_PATTERN = re.compile(
    r"gitlab\.com/(.+?)/-/jobs/(\d+)"
)

# Matches bare pipeline ID: #12345 or just 12345 (5+ digits)
BARE_PIPELINE_ID_PATTERN = re.compile(r"#?(\d{5,})")


def parse_pipeline_url(text: str) -> Optional[Tuple[str, int]]:
    """Extract (project_path, pipeline_id) from a GitLab pipeline URL, job URL, or bare ID.

    Handles:
    - Pipeline URL: https://gitlab.com/my-org/platform/e2e-tests/-/pipelines/2652454456
    - Job URL: https://gitlab.com/my-org/platform/e2e-tests/-/jobs/15183051021
      → resolves job to its parent pipeline via API
    - Bare ID with hash: #2652454456
    - Bare ID: 2652454456

    Returns (project_path, pipeline_id) or None if no reference found.
    """
    # Try full pipeline URL first
    match = GITLAB_PIPELINE_URL_PATTERN.search(text)
    if match:
        return match.group(1), int(match.group(2))

    # Try job URL — resolve to parent pipeline
    match = GITLAB_JOB_URL_PATTERN.search(text)
    if match:
        project_path = match.group(1)
        job_id = int(match.group(2))
        pipeline_id = _resolve_job_to_pipeline(project_path, job_id)
        if pipeline_id:
            return project_path, pipeline_id
        # If resolution fails, return None — we can't investigate without the pipeline
        return None

    # Try bare pipeline ID (requires default project to be configured)
    match = BARE_PIPELINE_ID_PATTERN.search(text)
    if match and PIPELINE_DEFAULT_PROJECT:
        return PIPELINE_DEFAULT_PROJECT, int(match.group(1))

    return None


def parse_job_url(text: str) -> Optional[Tuple[str, int]]:
    """Extract (project_path, job_id) from a GitLab job URL.

    Returns None if no job URL found.
    """
    match = GITLAB_JOB_URL_PATTERN.search(text)
    if match:
        return match.group(1), int(match.group(2))
    return None


def extract_all_pipeline_refs(text: str) -> list[Tuple[str, int]]:
    """Extract all pipeline references from a text block.

    Handles both pipeline URLs and job URLs.
    Useful when a user mentions multiple pipelines.
    """
    refs = []
    seen_ids = set()

    # Pipeline URLs
    for match in GITLAB_PIPELINE_URL_PATTERN.finditer(text):
        pid = int(match.group(2))
        if pid not in seen_ids:
            refs.append((match.group(1), pid))
            seen_ids.add(pid)

    # Job URLs — resolve to pipeline
    for match in GITLAB_JOB_URL_PATTERN.finditer(text):
        project_path = match.group(1)
        job_id = int(match.group(2))
        pipeline_id = _resolve_job_to_pipeline(project_path, job_id)
        if pipeline_id and pipeline_id not in seen_ids:
            refs.append((project_path, pipeline_id))
            seen_ids.add(pipeline_id)

    # Bare IDs (only if we have a default project and haven't already found URLs)
    if not refs and PIPELINE_DEFAULT_PROJECT:
        for match in BARE_PIPELINE_ID_PATTERN.finditer(text):
            pid = int(match.group(1))
            if pid not in seen_ids:
                refs.append((PIPELINE_DEFAULT_PROJECT, pid))
                seen_ids.add(pid)

    return refs


def _resolve_job_to_pipeline(project_path: str, job_id: int) -> Optional[int]:
    """Resolve a job ID to its parent pipeline ID via GitLab API.

    GET /projects/{id}/jobs/{job_id} → response.pipeline.id
    """
    try:
        import requests
        from urllib.parse import quote
        from src.core.config import resolve_gitlab_token
        from src.integrations.resilience import with_retry
        from src.common.logger import get_logger

        logger = get_logger()

        repo_url = f"https://gitlab.com/{project_path}"
        headers = {"PRIVATE-TOKEN": resolve_gitlab_token(repo_url)}
        pid = quote(project_path, safe="")
        url = f"https://gitlab.com/api/v4/projects/{pid}/jobs/{job_id}"

        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            pipeline = data.get("pipeline", {})
            pipeline_id = pipeline.get("id")
            if pipeline_id:
                logger.info(f"[url_parser] resolved job {job_id} → pipeline {pipeline_id}")
                return int(pipeline_id)

        logger.warning(f"[url_parser] could not resolve job {job_id} to pipeline (HTTP {resp.status_code})")
        return None

    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[url_parser] job resolution failed for {job_id}: {e}")
        return None
