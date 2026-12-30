"""GitLab source code fetcher tool with error handling, input validation, and retry logic."""

import os
import json
import requests
from pathlib import Path
from urllib.parse import quote
from langchain_core.tools import tool
from src.core.config import GITLAB_TOKEN, GITLAB_REPO_URL, resolve_gitlab_token
from src.core.pageindex import get_repo_tree, search_repo_tree
from src.common.error_handling import GitLabError, handle_gitlab_error
from src.security.input_validator import InputValidator
from src.integrations.resilience import with_retry
from src.common.logger import get_logger

logger = get_logger()

GITLAB_GROUP_URL = os.environ.get("GITLAB_GROUP_URL", "https://gitlab.com/my-org/platform/services")

# Multi-group discovery: parse GITLAB_GROUP_URLS (comma-separated) for all groups to scan
# Falls back to GITLAB_GROUP_URL if not set
_GITLAB_GROUP_URLS_RAW = os.environ.get("GITLAB_GROUP_URLS", "")


def _get_all_group_urls() -> list[str]:
    """Return all GitLab group URLs to scan for repo discovery.
    Sources (in order):
    1. GITLAB_GROUP_URLS env var (comma-separated list of full group URLs)
    2. GITLAB_GROUP_URL env var (single group, legacy)
    """
    urls: list[str] = []
    if _GITLAB_GROUP_URLS_RAW:
        for url in _GITLAB_GROUP_URLS_RAW.split(","):
            url = url.strip()
            if url:
                urls.append(url)
    if not urls and GITLAB_GROUP_URL:
        urls.append(GITLAB_GROUP_URL)
    return urls

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = PROJECT_ROOT / "config"
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
SERVICE_REPOS_FILE = CONFIG_DIR / "service_repos.json"

_service_map = None


def _load_service_map() -> dict:
    global _service_map
    config_path = SERVICE_REPOS_FILE
    if config_path.exists():
        try:
            text = config_path.read_text(encoding="utf-8").strip()
            if text:
                _service_map = {k: v for k, v in json.loads(text).items() if not k.startswith("_")}
            else:
                _service_map = {}
        except (json.JSONDecodeError, ValueError):
            _service_map = {}
    else:
        _service_map = {}
    return _service_map


def get_repo_for_service(service_name: str) -> dict | None:
    """Resolve a service name to its repo config."""
    svc_map = _load_service_map()
    return svc_map.get(service_name)


def _gitlab_headers(repo_url: str = ""):
    return {"PRIVATE-TOKEN": resolve_gitlab_token(repo_url)}


def _get_project_id(repo_url: str) -> str:
    path = repo_url.replace("https://gitlab.com/", "").rstrip("/")
    return quote(path, safe="")


@with_retry(max_attempts=3, timeout=15.0)
def _fetch_file_with_retry(repo_url: str, file_path: str, ref: str = "main") -> str:
    project_id = _get_project_id(repo_url)
    encoded_path = quote(file_path, safe="")
    url = f"https://gitlab.com/api/v4/projects/{project_id}/repository/files/{encoded_path}/raw?ref={ref}"
    headers = _gitlab_headers(repo_url)
    resp = requests.get(url, headers=headers, timeout=10)
    if resp.status_code == 404 and ref != "master":
        resp = requests.get(url.replace(f"ref={ref}", "ref=master"), headers=headers, timeout=10)
    return resp


def fetch_file(repo_url: str, file_path: str, ref: str = "main") -> str:
    if not file_path or len(file_path) > 1000:
        return f"Error: Invalid file path"
    
    try:
        resp = _fetch_file_with_retry(repo_url, file_path, ref)
        if resp.status_code != 200:
            error_ctx = handle_gitlab_error(Exception(f"HTTP {resp.status_code}"), f"Fetching {file_path}")
            logger.error(f"[gitlab] {error_ctx.message}")
            return f"Error: {error_ctx.user_message}"
        return resp.text
    except requests.Timeout as e:
        error_ctx = handle_gitlab_error(e, f"Fetching {file_path}")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"
    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Fetching {file_path}")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"


def list_directory(repo_url: str, dir_path: str, ref: str = "main") -> list[str]:
    project_id = _get_project_id(repo_url)
    url = f"https://gitlab.com/api/v4/projects/{project_id}/repository/tree?path={quote(dir_path, safe='')}&ref={ref}&per_page=100"
    headers = _gitlab_headers(repo_url)
    
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            resp = requests.get(url.replace(f"ref={ref}", "ref=master"), headers=headers, timeout=10)
        if resp.status_code != 200:
            return []
        return [item["path"] for item in resp.json()]
    except requests.Timeout:
        return []
    except Exception:
        return []


def _list_all_files(repo_url: str, ref: str, dir_path: str = "", **kwargs) -> list[str]:
    """List all files in a GitLab repo using recursive tree API (single call)."""
    project_id = _get_project_id(repo_url)
    all_files = []
    page = 1
    headers = _gitlab_headers(repo_url)
    
    while page <= 10:
        url = (
            f"https://gitlab.com/api/v4/projects/{project_id}/repository/tree"
            f"?path={quote(dir_path, safe='')}&ref={ref}&recursive=true&per_page=100&page={page}"
        )
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code != 200:
                if page == 1 and ref != "master":
                    resp = requests.get(url.replace(f"ref={ref}", "ref=master"), headers=headers, timeout=15)
                if resp.status_code != 200:
                    break
            items = resp.json()
            if not items:
                break
            for item in items:
                if item.get("type") == "blob":
                    all_files.append(item["path"])
            if len(items) < 100:
                break
            page += 1
        except requests.Timeout:
            break
        except Exception:
            break
    
    return all_files


def _ensure_tree(service_name: str, repo_url: str, ref: str, src_path: str) -> "DocNode | None":
    """Get tree from any available source — memory, disk, or GitLab. Always returns a tree or None."""
    tree = get_repo_tree(service_name)
    if tree:
        return tree
    files = _list_all_files(repo_url, ref, src_path) or _list_all_files(repo_url, ref)
    if not files:
        return None
    return get_repo_tree(service_name, files)


def _fetch_relevant_files(repo_url: str, ref: str, src_path: str, query: str, service_name: str = "repo") -> str:
    tree = _ensure_tree(service_name, repo_url, ref, src_path)
    if not tree:
        return f"Could not list files in {repo_url} (ref={ref})"

    paths = search_repo_tree(tree, query)
    if not paths:
        return "PageIndex could not find relevant files for this query."

    results = []
    total_chars = 0
    max_chars = 30000
    for path in paths:
        if total_chars >= max_chars:
            results.append(f"\n... [truncated, {max_chars} char limit reached]")
            break
        content = fetch_file(repo_url, path, ref)
        results.append(f"📄 {path}\n```\n{content}\n```")
        total_chars += len(content)

    return "\n\n---\n\n".join(results) if results else "No files fetched."


@tool
def search_gitlab_source(query: str) -> str:
    """Fetch actual source code from the DEFAULT GitLab repo (GITLAB_REPO_URL in .env).
    Only use this for the default configured repo. For other services, use search_service_code instead."""
    if not GITLAB_REPO_URL:
        return "Error: GITLAB_REPO_URL not set in environment."
    return _fetch_relevant_files(GITLAB_REPO_URL, "main", "src", query, service_name="default-repo")


def add_service_repo(service_name: str, repo_url: str, branch: str = "main", src_path: str = "", description: str = "") -> None:
    """Save a new service-to-repo mapping to service_repos.json."""
    global _service_map
    config_path = SERVICE_REPOS_FILE

    full_data = {}
    if config_path.exists():
        try:
            text = config_path.read_text(encoding="utf-8").strip()
            if text:
                full_data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            pass

    existing_desc = full_data.get(service_name, {}).get("description", "")
    full_data[service_name] = {
        "repo_url": repo_url.rstrip("/"),
        "branch": branch,
        "src_path": src_path,
        "description": description or existing_desc,
    }

    config_path.write_text(json.dumps(full_data, indent=2), encoding="utf-8")
    _service_map = None


def _auto_discover_if_missing(service_name: str) -> dict | None:
    """If service not in repo map, auto-discover from ALL configured GitLab groups and retry."""
    config = get_repo_for_service(service_name)
    if config:
        return config
    try:
        global _service_map
        # Scan all configured groups (not just the default one)
        for group_url in _get_all_group_urls():
            projects = _discover_group_repos(group_url)
            for proj in projects:
                name = proj.get("path", proj.get("name", ""))
                web_url = proj.get("web_url", "")
                default_branch = proj.get("default_branch", "main")
                if name and web_url and name not in _load_service_map():
                    add_service_repo(name, web_url, branch=default_branch, src_path="")
        _service_map = None
        return get_repo_for_service(service_name)
    except Exception:
        return None


@tool
def register_service_repo(service_name: str, repo_url: str, branch: str = "main", src_path: str = "") -> str:
    """Register a new service-to-GitLab-repo mapping. Use this when the user provides a repo URL
    for a service that is not yet in the known service list.
    After registering, you can use search_service_code to search the repo."""
    if not InputValidator.validate_service_name(service_name):
        return f"Error: Invalid service name format. Use alphanumeric, hyphens, dots, underscores only."
    if not repo_url or len(repo_url) > 500:
        return f"Error: Invalid repository URL."
    if not InputValidator.validate_service_name(branch):
        return f"Error: Invalid branch name format."
    
    try:
        add_service_repo(service_name, repo_url, branch, src_path)
        return f"Saved: {service_name} -> {repo_url} (branch: {branch}, src: {src_path or 'root'}). You can now use search_service_code for this service."
    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Registering {service_name}")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"


@with_retry(max_attempts=3, timeout=20.0)
def _fetch_group_projects(url: str, headers: dict) -> requests.Response:
    return requests.get(url, headers=headers, timeout=15)


def _discover_group_repos(group_url: str = GITLAB_GROUP_URL) -> list[dict]:
    """Recursively discover all repos under a GitLab group."""
    if not group_url or len(group_url) > 500:
        return []
    
    group_path = group_url.replace("https://gitlab.com/", "").rstrip("/")
    encoded = quote(group_path, safe="")
    headers = _gitlab_headers(group_url)
    all_projects = []
    page = 1
    
    while page <= 20:
        url = (
            f"https://gitlab.com/api/v4/groups/{encoded}/projects"
            f"?include_subgroups=true&per_page=100&page={page}&simple=true"
        )
        try:
            resp = _fetch_group_projects(url, headers)
            if resp.status_code != 200:
                error_ctx = handle_gitlab_error(Exception(f"HTTP {resp.status_code}"), f"Discovering {group_url}")
                logger.error(f"[gitlab] {error_ctx.message}")
                break
            projects = resp.json()
            if not projects:
                break
            all_projects.extend(projects)
            if len(projects) < 100:
                break
            page += 1
        except requests.Timeout as e:
            error_ctx = handle_gitlab_error(e, f"Discovering {group_url}")
            logger.error(f"[gitlab] {error_ctx.message}")
            break
        except Exception as e:
            error_ctx = handle_gitlab_error(e, f"Discovering {group_url}")
            logger.error(f"[gitlab] {error_ctx.message}")
            break
    
    return all_projects


@tool
def discover_and_register_repos() -> str:
    """Auto-discover ALL service repos under the parent GitLab group and register them.
    Use this when a service is not found in the known repos, or when the user asks to refresh/sync repos.
    Scans the configured GITLAB_GROUP_URL recursively."""
    try:
        projects = _discover_group_repos()
    except Exception as e:
        error_ctx = handle_gitlab_error(e, "Discovering repos")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"
    
    if not projects:
        return "No projects found under the GitLab group."

    existing = _load_service_map()
    added = []
    for proj in projects:
        name = proj.get("path", proj.get("name", ""))
        web_url = proj.get("web_url", "")
        default_branch = proj.get("default_branch", "main")
        if not name or not web_url:
            continue
        if name not in existing:
            add_service_repo(name, web_url, branch=default_branch, src_path="")
            added.append(f"+ {name}: {web_url} (branch: {default_branch})")

    if added:
        return f"Discovered and registered {len(added)} new repos:\n" + "\n".join(added)
    return f"All {len(projects)} repos already registered. No new ones found."


@tool
def list_service_repos() -> str:
    """List all known microservices and their GitLab repo mappings.
    Use this to check if a service discovered in traces/logs has a known repo before searching its code."""
    svc_map = _load_service_map()
    if not svc_map:
        return "No service-to-repo mappings configured."
    lines = []
    for name, cfg in svc_map.items():
        desc = cfg.get("description", "")
        suffix = f" — {desc}" if desc else ""
        lines.append(f"- {name}: {cfg['repo_url']} (branch: {cfg.get('branch', 'main')}){suffix}")
    return "\n".join(lines)


@tool
def get_service_structure(service_name: str) -> str:
    """Get the complete project structure (file tree) of a service. Returns the full directory/file tree.
    Use this for architecture analysis, understanding project layout, and identifying modules/components.
    This is FAST — uses cached PageIndex, no file content fetching.
    If the service repo is not registered yet, this tool will auto-discover repos from the parent GitLab group.
    For actual source code content, use search_service_code instead."""
    from src.core.pageindex import _build_toc
    config = _auto_discover_if_missing(service_name)

    if not config:
        available = ", ".join(_load_service_map().keys())
        return f"No repo mapping for '{service_name}' even after auto-discovery. Available: {available}."

    repo_url = config["repo_url"]
    ref = config.get("branch", "main")
    src_path = config.get("src_path", "src")

    tree = get_repo_tree(service_name)
    if not tree:
        src_files = _list_all_files(repo_url, ref, src_path)
        if not src_files:
            src_files = _list_all_files(repo_url, ref)
        if not src_files:
            return f"Could not list files in {repo_url}"
        tree = get_repo_tree(service_name, src_files)

    toc = _build_toc(tree)
    return f"Service: {service_name}\nRepo: {repo_url}\n\nProject Structure:\n{toc}"


def _parse_gitlab_url(url: str) -> tuple[str, str | None, str | None]:
    """Parse a GitLab URL to extract project path, MR Iid, and type.
    Returns (project_path, mr_iid, url_type).
    """
    import re
    url = url.rstrip("/")
    mr_match = re.match(r'https://gitlab\.com/(.+?)/-/merge_requests/(\d+)', url)
    if mr_match:
        return mr_match.group(1), mr_match.group(2), "mr"
    repo_match = re.match(r'https://gitlab\.com/(.+?)(?:\.git)?$', url)
    if repo_match:
        return repo_match.group(1), None, "repo"
    return url, None, None


@tool
def fetch_gitlab_mr(mr_url: str) -> str:
    """Fetch a GitLab Merge Request diff and details from a URL.
    Accepts URLs like: https://gitlab.com/group/project/-/merge_requests/123
    Returns the MR title, description, changed files, and code diffs.
    Use this when the user shares a GitLab MR link."""
    project_path, mr_iid, url_type = _parse_gitlab_url(mr_url)
    if url_type != "mr" or not mr_iid:
        return f"Could not parse MR URL: {mr_url}. Expected format: https://gitlab.com/group/project/-/merge_requests/123"
    return _fetch_mr_details(project_path, mr_iid)


@with_retry(max_attempts=2, timeout=20.0)
def _fetch_mrs_with_retry(url: str, headers: dict) -> requests.Response:
    return requests.get(url, headers=headers, timeout=15)


@tool
def search_recent_mrs(service_name: str, state: str = "merged", limit: int = 10, created_after: str = "", created_before: str = "") -> str:
    """Search recent Merge Requests for a service repo.
    Use this to check what was recently merged or is currently open in a service.
    Useful for incident investigation — a recent MR might have caused the issue.
    state: 'merged', 'opened', 'closed', or 'all'. Default: 'merged' (most recent deployments).
    created_after/created_before: optional ISO 8601 dates to filter by date range (e.g. '2026-06-01T00:00:00Z').
    Returns list of MRs with title, author, date, and changed files."""
    if not InputValidator.validate_service_name(service_name):
        return f"Error: Invalid service name format."
    if limit < 1 or limit > 100:
        limit = 10
    
    config = _auto_discover_if_missing(service_name)
    if not config:
        available = ", ".join(list(_load_service_map().keys())[:20])
        return f"No repo found for '{service_name}'. Available: {available}"

    repo_url = config["repo_url"]
    encoded_project = _get_project_id(repo_url)

    params = f"?state={state}&order_by=updated_at&sort=desc&per_page={limit}"
    if created_after and len(created_after) < 100:
        params += f"&created_after={created_after}"
    if created_before and len(created_before) < 100:
        params += f"&created_before={created_before}"

    try:
        resp = _fetch_mrs_with_retry(
            f"https://gitlab.com/api/v4/projects/{encoded_project}/merge_requests{params}",
            _gitlab_headers(repo_url)
        )
        if resp.status_code != 200:
            error_ctx = handle_gitlab_error(Exception(f"HTTP {resp.status_code}"), f"Searching MRs for {service_name}")
            logger.error(f"[gitlab] {error_ctx.message}")
            return f"Error: {error_ctx.user_message}"

        mrs = resp.json()
        if not mrs:
            return f"No {state} MRs found for {service_name}."

        lines = [f"Recent {state} MRs for {service_name} ({repo_url}):\n"]
        for mr in mrs:
            merged_at = mr.get("merged_at", "")
            updated_at = mr.get("updated_at", "")
            date = merged_at or updated_at or "?"
            lines.append(
                f"- !{mr['iid']}: {mr.get('title', 'No title')}\n"
                f"  Author: {mr.get('author', {}).get('name', '?')} | "
                f"{mr.get('source_branch', '?')} → {mr.get('target_branch', '?')} | "
                f"Date: {date[:10]}\n"
                f"  URL: {mr.get('web_url', '')}"
            )

        return "\n".join(lines)
    except requests.Timeout as e:
        error_ctx = handle_gitlab_error(e, f"Searching MRs for {service_name}")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"
    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Searching MRs for {service_name}")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"


@tool
def fetch_mr_diff(service_name: str, mr_iid: int) -> str:
    """Fetch the full diff of a specific Merge Request by its IID number for a service.
    Use this after search_recent_mrs to dig into a specific MR's code changes.
    Returns changed files with full code diffs."""
    config = _auto_discover_if_missing(service_name)
    if not config:
        return f"No repo found for '{service_name}'."

    repo_url = config["repo_url"]
    project_path = repo_url.replace("https://gitlab.com/", "").rstrip("/")
    return _fetch_mr_details(project_path, str(mr_iid))


@with_retry(max_attempts=2, timeout=20.0)
def _fetch_mr_resp_with_retry(url: str, headers: dict) -> requests.Response:
    return requests.get(url, headers=headers, timeout=15)


def _fetch_mr_details(project_path: str, mr_iid: str) -> str:
    """Fetch MR details + diffs from GitLab API."""
    if not project_path or len(project_path) > 500 or not mr_iid:
        return f"Error: Invalid project path or MR ID."
    
    encoded_project = quote(project_path, safe="")
    repo_url = f"https://gitlab.com/{project_path}"
    headers = _gitlab_headers(repo_url)

    try:
        mr_resp = _fetch_mr_resp_with_retry(
            f"https://gitlab.com/api/v4/projects/{encoded_project}/merge_requests/{mr_iid}",
            headers
        )
        if mr_resp.status_code != 200:
            error_ctx = handle_gitlab_error(Exception(f"HTTP {mr_resp.status_code}"), f"Fetching MR !{mr_iid}")
            logger.error(f"[gitlab] {error_ctx.message}")
            return f"Error: {error_ctx.user_message}"

        mr_data = mr_resp.json()
        parts = [
            f"MR !{mr_iid}: {mr_data.get('title', 'No title')}",
            f"State: {mr_data.get('state', '?')}",
            f"Author: {mr_data.get('author', {}).get('name', '?')}",
            f"Source: {mr_data.get('source_branch', '?')} → {mr_data.get('target_branch', '?')}",
            f"Merged: {mr_data.get('merged_at', 'not merged')}",
        ]
        desc = mr_data.get("description", "")
        if desc:
            parts.append(f"Description:\n{desc[:2000]}")

        diffs_resp = _fetch_mr_resp_with_retry(
            f"https://gitlab.com/api/v4/projects/{encoded_project}/merge_requests/{mr_iid}/diffs",
            headers
        )
        if diffs_resp.status_code == 200:
            diffs = diffs_resp.json()
            parts.append(f"\nChanged files ({len(diffs)}):")
            total_chars = 0
            max_chars = 20000
            for d in diffs:
                file_path = d.get("new_path", d.get("old_path", "?"))
                parts.append(f"\n📄 {file_path}")
                diff_text = d.get("diff", "")
                if diff_text:
                    if total_chars + len(diff_text) > max_chars:
                        parts.append(f"  [diff truncated — {max_chars} char limit]")
                        break
                    parts.append(f"```diff\n{diff_text}\n```")
                    total_chars += len(diff_text)

        return "\n".join(parts)
    except requests.Timeout as e:
        error_ctx = handle_gitlab_error(e, f"Fetching MR !{mr_iid}")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"
    except Exception as e:
        error_ctx = handle_gitlab_error(e, f"Fetching MR !{mr_iid}")
        logger.error(f"[gitlab] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"


@tool
def get_service_toc(service_name: str) -> str:
    """Get the file structure (TOC) of a service repo.
    Use this when you want to understand what files exist before deciding which ones to read.
    Returns a tree of all folders and files. Cached after first call — instant on repeat calls.
    If not cached, fetches file list from GitLab and builds it automatically.
    """
    from src.core.pageindex import get_cached_toc, _build_toc
    config = _auto_discover_if_missing(service_name)
    if not config:
        return f"No repo found for '{service_name}'. Use discover_and_register_repos or register_service_repo first."

    toc = get_cached_toc(service_name)
    if toc:
        return f"Service: {service_name}\nRepo: {config['repo_url']}\n\n{toc}"

    repo_url = config["repo_url"]
    ref = config.get("branch", "main")
    src_path = config.get("src_path", "")
    tree = _ensure_tree(service_name, repo_url, ref, src_path)
    if not tree:
        return f"Could not build file tree for {service_name}."
    return f"Service: {service_name}\nRepo: {repo_url}\n\n{_build_toc(tree)}"


@tool
def search_service_code(service_name: str, query: str) -> str:
    """Search and fetch source code files from a service repo most relevant to a query.

    For any service there are often multiple repos registered with different names.
    Call list_service_repos or get_service_toc first to understand what exists, then decide
    which repo to search based on the repo name and what you need:
    - Repo name matches the service (e.g. 'inventory-api', 'catalog-api') — source code repo.
      Use for: bugs, memory leaks, exceptions, slow endpoints, business logic.
    - Repo name has a deployment-related suffix (e.g. '-ci', '-cd', '-deploy') — infra/pipeline repo.
      Use for: resource limits, CPU/memory config, liveness probe config, Helm values.
    Use your judgment based on the actual repo names, not hardcoded patterns.

    If the service repo is not registered, this tool will auto-discover repos from the parent GitLab group.
    """
    config = _auto_discover_if_missing(service_name)
    if not config:
        available = ", ".join(_load_service_map().keys())
        return (
            f"No repo mapping found for service '{service_name}' even after auto-discovery. "
            f"Available services: {available}. "
            f"ASK THE USER for the GitLab repo URL for '{service_name}', then use register_service_repo to save it."
        )

    repo_url = config["repo_url"]
    ref = config.get("branch", "main")
    src_path = config.get("src_path", "")
    header = f"Service: {service_name}\nRepo: {repo_url}\nDescription: {config.get('description', '')}\n\n"
    return header + _fetch_relevant_files(repo_url, ref, src_path, query, service_name=service_name)
