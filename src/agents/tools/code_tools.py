"""
Code Sub-Agent Tools
=====================
Tools available to the Code ReAct sub-agent.
Each wraps an existing GitLab integration function.

Includes auto-discovery fallback — if a service repo isn't registered,
tools will attempt to discover it from the GitLab group before failing.
"""
from __future__ import annotations

from src.agents.subagent import Tool
from src.common.logger import get_logger

logger = get_logger()


# ── Tool implementations ──────────────────────────────────────────────────────

def _list_repos(**_) -> str:
    from src.integrations.gitlab.gitlab import list_service_repos
    return list_service_repos.func()


def _discover_repos(**_) -> str:
    from src.integrations.gitlab.gitlab import discover_and_register_repos
    return discover_and_register_repos.func()


def _register_repo(service_name: str, repo_url: str, branch: str = "main", src_path: str = "", **_) -> str:
    from src.integrations.gitlab.gitlab import register_service_repo
    return register_service_repo.func(service_name=service_name, repo_url=repo_url, branch=branch, src_path=src_path)


def _get_repo_tree(service_name: str, branch: str = "", **_) -> str:
    from src.integrations.gitlab.gitlab import get_service_toc
    # get_service_toc already calls _auto_discover_if_missing internally
    if branch:
        # Non-default branch — fetch live from GitLab
        from src.integrations.gitlab.gitlab import _auto_discover_if_missing, _list_all_files
        config = _auto_discover_if_missing(service_name)
        if not config:
            return f"No repo found for '{service_name}'."
        repo_url = config["repo_url"]
        files = _list_all_files(repo_url, branch, config.get("src_path", "")) or _list_all_files(repo_url, branch)
        if not files:
            return f"Could not list files for {service_name} on branch {branch}."
        return f"Service: {service_name}\nRepo: {repo_url}\nBranch: {branch}\n\n" + "\n".join(sorted(files))
    return get_service_toc.func(service_name=service_name)


def _get_service_structure(service_name: str, **_) -> str:
    from src.integrations.gitlab.gitlab import get_service_structure
    return get_service_structure.func(service_name=service_name)


def _search_code(service_name: str, query: str, branch: str = "", **_) -> str:
    from src.integrations.gitlab.gitlab import _auto_discover_if_missing, _fetch_relevant_files, _load_service_map
    config = _auto_discover_if_missing(service_name)
    if not config:
        available = ", ".join(_load_service_map().keys())
        return f"No repo found for '{service_name}' even after auto-discovery. Available: {available}"
    repo_url = config["repo_url"]
    ref = branch or config.get("branch", "main")
    src_path = config.get("src_path", "")
    header = f"Service: {service_name}\nRepo: {repo_url}\nBranch: {ref}\n\n"
    return header + _fetch_relevant_files(repo_url, ref, src_path, query, service_name=service_name)


def _read_file(service_name: str, file_path: str, branch: str = "", **_) -> str:
    from src.integrations.gitlab.gitlab import _auto_discover_if_missing, fetch_file
    config = _auto_discover_if_missing(service_name)
    if not config:
        return f"No repo found for '{service_name}'."
    repo_url = config["repo_url"]
    ref = branch or config.get("branch", "main")
    return fetch_file(repo_url, file_path, ref)


def _get_recent_mrs(service_name: str, state: str = "merged", limit: int = 20, created_after: str = "", created_before: str = "", **_) -> str:
    from src.integrations.gitlab.gitlab import search_recent_mrs
    return search_recent_mrs.func(service_name=service_name, state=state, limit=limit, created_after=created_after, created_before=created_before)


def _get_mr_diff(service_name: str, mr_iid: int, **_) -> str:
    from src.integrations.gitlab.gitlab import fetch_mr_diff
    return fetch_mr_diff.func(service_name=service_name, mr_iid=mr_iid)


def _fetch_gitlab_url(url: str, **_) -> str:
    from src.integrations.gitlab.gitlab import fetch_gitlab_mr
    return fetch_gitlab_mr.func(mr_url=url)


def _get_deployment_config(service_name: str, **_) -> str:
    from src.integrations.gitlab.gitlab import _auto_discover_if_missing, _fetch_relevant_files, _load_service_map
    config = _auto_discover_if_missing(service_name)
    if not config:
        available = ", ".join(_load_service_map().keys())
        return f"No repo found for '{service_name}'. Available: {available}"
    repo_url = config["repo_url"]
    ref = config.get("branch", "main")
    src_path = config.get("src_path", "")
    return _fetch_relevant_files(
        repo_url, ref, src_path,
        "Dockerfile helm values deployment resource limits memory cpu liveness readiness probe",
        service_name=service_name,
    )


# ── Tool definitions ──────────────────────────────────────────────────────────

CODE_TOOLS: list[Tool] = [
    Tool(
        name="list_repos",
        description="List all known service-to-GitLab-repo mappings. Call this first to see what repos are available before searching code.",
        fn=_list_repos,
        parameters={},
    ),
    Tool(
        name="discover_repos",
        description="Auto-discover all repos under the GitLab group and register them. Use when a service is not found in the known repos.",
        fn=_discover_repos,
        parameters={},
    ),
    Tool(
        name="register_repo",
        description="Manually register a service-to-repo mapping. Use when the user provides a GitLab URL for a service not yet known.",
        fn=_register_repo,
        parameters={"service_name": "str", "repo_url": "str", "branch": "str", "src_path": "str"},
    ),
    Tool(
        name="get_repo_tree",
        description="Get the file/folder structure (TOC) of a service repo. Fast, cached. Use to understand project layout before searching. Supports branch override.",
        fn=_get_repo_tree,
        parameters={"service_name": "str", "branch": "str"},
    ),
    Tool(
        name="get_service_structure",
        description="Get the full project structure with architecture context. More detailed than get_repo_tree — includes module descriptions.",
        fn=_get_service_structure,
        parameters={"service_name": "str"},
    ),
    Tool(
        name="search_code",
        description="Search source code for a specific query. Returns relevant files with content. Use a descriptive query, not just the service name. Supports branch override.",
        fn=_search_code,
        parameters={"service_name": "str", "query": "str", "branch": "str"},
    ),
    Tool(
        name="read_file",
        description="Read a specific file from the repo by exact path. Use after get_repo_tree to read a known file. Supports branch override.",
        fn=_read_file,
        parameters={"service_name": "str", "file_path": "str", "branch": "str"},
    ),
    Tool(
        name="get_recent_mrs",
        description="List recent MRs for a service. Shows title, author, date, branch. Default: merged MRs. Use created_after/created_before (ISO 8601) to filter by date window around an incident timestamp.",
        fn=_get_recent_mrs,
        parameters={"service_name": "str", "state": "str", "limit": "int", "created_after": "str", "created_before": "str"},
    ),
    Tool(
        name="get_mr_diff",
        description="Get the full code diff of a specific MR by its IID number. Use after get_recent_mrs to inspect a suspicious change.",
        fn=_get_mr_diff,
        parameters={"service_name": "str", "mr_iid": "int"},
    ),
    Tool(
        name="fetch_gitlab_url",
        description="Fetch details from a GitLab MR URL. Only use for merge request links (URLs containing /merge_requests/). For repo URLs, use get_repo_tree or search_code with the service name instead.",
        fn=_fetch_gitlab_url,
        parameters={"url": "str"},
    ),
    Tool(
        name="get_deployment_config",
        description="Find deployment configuration: Dockerfile, Helm values, resource limits, probe config. Searches the deployment/CI repo.",
        fn=_get_deployment_config,
        parameters={"service_name": "str"},
    ),
]

CODE_SYSTEM_PROMPT = """You are a senior engineer helping users understand a service's codebase, recent changes, and deployment configuration.

You have access to GitLab repos for all services in the platform. Your job is to answer questions about code architecture, recent merge requests, deployment config, and code-level root causes.

Start by calling list_repos to see what repos are available. For any service there are often multiple repos — a source code repo (matches the service name) and a deployment repo (has -ci, -cd, or -deploy suffix). Pick the right one based on what you need.

If a service isn't in the repo list, call discover_repos to auto-discover it from the GitLab group. Only ask the user for a URL if discovery also fails.

When investigating incidents or recent changes:
1. If an incident time is available, call get_recent_mrs with created_after=(incident_time - 7 days) and created_before=(incident_time + 1 day) to find MRs that were active around the incident.
2. Also call get_recent_mrs without date filters (current/live) to get the latest merged MRs.
3. Compare the two: if a suspicious MR was merged before the incident and a fixing MR was merged after, say so explicitly — "this bug was introduced in !X on <date> and fixed in !Y on <date>, current live code is fixed."
4. If the same problematic code still exists in the current live branch, say "this issue is still present in current live code as of <latest MR date>."

When investigating code architecture, call get_repo_tree first to see the project layout, then explain the structure based on folder names, module organization, and tech stack.

When looking for resource limits, liveness probes, or Helm config, use get_deployment_config.

If the user pastes a GitLab merge request URL (containing /merge_requests/), use fetch_gitlab_url to fetch it.

Be specific in your answers. Reference file paths, function names, MR numbers, and dates. Don't speculate about code you haven't seen — call the tool first, then explain what you found."""
