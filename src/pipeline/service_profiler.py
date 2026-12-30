"""
Service Profiler
=================
Generates structured context profiles for services by analyzing their GitLab repos.
Profiles are cached as markdown files (similar to .kiro/steering/ format) and used
by the Code agent as pre-loaded context during investigations.

Per service, generates 3 files:
- product.md   — What the service does, who uses it, key capabilities
- tech.md      — Language, framework, dependencies, build commands
- structure.md — Directory layout, entry points, key modules

Cache location: src/cache/service_profiles/{service_name}/
  ├── product.md
  ├── tech.md
  └── structure.md

Usage:
    from src.pipeline.service_profiler import get_or_build_profile, get_profile_context_for_agent

    # Get formatted context for the Code agent
    context = get_profile_context_for_agent("order-service")

    # Force rebuild
    build_profile("order-service", force=True)
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("rca")

_CACHE_DIR = Path("cache/service_profiles")
_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Max age before profile is considered stale (7 days)
_MAX_AGE_SECONDS = 7 * 24 * 3600


def get_or_build_profile(service_name: str) -> dict | None:
    """Get cached profile or build a new one. Returns None if repo not available.
    
    Staleness check:
    1. If _meta.json missing → build
    2. If latest commit on main differs from cached commit → rebuild
    3. If >7 days old and can't check commit → rebuild
    4. Otherwise → use cache
    
    Handles name mismatch: cache may be stored under gitlab_name (e.g. "planoutcomereporting")
    while caller passes canonical K8s name (e.g. "order-service").
    """
    # Try local cache first (exact name, then normalized)
    cached = _load_cached(service_name)
    if not cached:
        normalized = service_name.replace("-", "")
        if normalized != service_name:
            cached = _load_cached(normalized)
    if cached:
        # Check if new commits exist (fast GitLab API call)
        if not _has_new_commits(service_name, cached):
            return cached

    # Try S3 if local missing
    if not cached:
        cached = _pull_from_s3(service_name)
        if cached and not _has_new_commits(service_name, cached):
            return cached

    return build_profile(service_name, force=False)


def build_profile(service_name: str, force: bool = False) -> dict | None:
    """Build a service profile from GitLab repo analysis.
    Generates 3 markdown files: product.md, tech.md, structure.md
    Tracks commit SHA for staleness detection.
    Backs up to S3 for persistence across pod restarts.
    """
    try:
        from src.integrations.gitlab.gitlab import get_repo_for_service
        from src.core.pageindex import get_cached_toc

        repo_config = get_repo_for_service(service_name)
        if not repo_config or not repo_config.get("repo_url"):
            logger.debug(f"[service_profiler] no repo for {service_name}")
            return _load_cached(service_name)

        repo_url = repo_config["repo_url"]
        branch = repo_config.get("branch", "main")

        # Get latest commit SHA for staleness tracking
        latest_commit = _get_latest_commit(repo_url, branch)

        # Get TOC (file tree)
        toc = get_cached_toc(service_name)
        if not toc:
            from src.integrations.gitlab.gitlab import _list_all_files
            files = _list_all_files(repo_url, branch)
            if not files:
                logger.warning(f"[service_profiler] no files found for {service_name}")
                return _load_cached(service_name)
            from src.core.pageindex import get_repo_tree, _build_toc
            tree = get_repo_tree(service_name, files)
            toc = _build_toc(tree) if tree else ""

        if not toc:
            return _load_cached(service_name)

        # Read key files for deeper understanding
        key_content = _fetch_key_files(repo_url, branch, toc)

        # Generate 3 markdown profiles via LLM
        profiles = _llm_generate_profiles(service_name, toc, key_content, repo_url)

        if profiles:
            _save_profiles(service_name, profiles, repo_url, latest_commit)
            # Backup to S3 in background
            import threading
            threading.Thread(target=_push_to_s3, args=(service_name,), daemon=True).start()
            logger.info(f"[service_profiler] built 3 profiles for {service_name} (commit={latest_commit[:8] if latest_commit else 'unknown'})")
            return _load_cached(service_name)

        return _load_cached(service_name)

    except Exception as e:
        logger.warning(f"[service_profiler] build failed for {service_name}: {e}")
        return _load_cached(service_name)


def get_profile_context_for_agent(service_name: str) -> str:
    """Return all 3 profile markdown files concatenated for injection into agent prompts.
    Returns empty string if no profile available.
    Does NOT trigger a build — profiles should be pre-built via CI or UI.
    
    Handles name mismatch: cache may be stored under gitlab_name (e.g. "planoutcomereporting")
    while caller passes canonical K8s name (e.g. "order-service").
    """
    svc_dir = _CACHE_DIR / service_name
    if not svc_dir.exists():
        # Try normalized name (strip hyphens) as fallback for gitlab_name match
        normalized = service_name.replace("-", "")
        alt_dir = _CACHE_DIR / normalized
        if alt_dir.exists():
            svc_dir = alt_dir
        else:
            # Try S3 pull (fast, no LLM calls)
            _pull_from_s3(service_name)

    if not svc_dir.exists():
        return ""

    parts = []
    for filename in ("product.md", "tech.md", "structure.md"):
        path = svc_dir / filename
        if path.exists():
            parts.append(path.read_text(encoding="utf-8"))

    return "\n\n---\n\n".join(parts)


# ── LLM Profile Generation ───────────────────────────────────────────────────

_PRODUCT_PROMPT = """You are generating a product overview for a service. Use EXACTLY this style and format:

--- EXAMPLE (from a real service) ---
# Sentinel — Product Overview

Sentinel is an AI-powered, **read-only** production incident investigation platform built for SRE/DevOps engineers. Engineers ask questions in plain English and receive evidence-backed root cause analysis (RCA) across Kubernetes, GCP, Prometheus, GitLab, and Confluence.

## Core Capabilities

- **Natural language incident investigation**: "why did order-service restart?"
- **T0 detection**: Bayesian ensemble voting to identify the exact moment an incident began
- **Multi-agent architecture**: Specialized agents (K8s, GCP, Code, Knowledge) each with focused domain tools

## Key Principles

- **Read-only**: No write operations to production systems.
- **Evidence-backed**: Every RCA includes source evidence with confidence scores.
- **Safety model**: LLM can only invoke pre-defined tools — no arbitrary command execution.

## Users

Internal SRE/DevOps engineers investigating production incidents.
--- END EXAMPLE ---

Now generate a similar product.md for this service:

Service: {service_name}
Repository: {repo_url}

File tree:
{toc}

Key files:
{key_content}

Write the product.md following the EXACT same structure: title, one-paragraph description, Core Capabilities (bold bullet points), Key Principles, Users.
Keep it concise (under 200 words). Return ONLY the markdown."""

_TECH_PROMPT = """You are generating a tech stack document for a service. Use EXACTLY this style and format:

--- EXAMPLE (from a real service) ---
# Sentinel — Tech Stack & Build

## Language & Runtime

- **Python 3.11** (strict — Dockerfile pins this version)

## Core Frameworks & Libraries

| Category | Library | Purpose |
|----------|---------|---------|
| LLM orchestration | LangChain, LangGraph | Agent graph, tool binding |
| UI | Streamlit | Web UI, chat interface |
| Data validation | Pydantic v2 | Schemas, structured outputs |
| Kubernetes | `kubernetes` Python client | Read-only K8s API queries |

## Infrastructure

- **Container**: Docker multi-stage build
- **Orchestration**: Helm chart deployed to AWS EKS
- **CI/CD**: GitLab CI with semantic-release

## Common Commands

```bash
streamlit run incident_app.py
python -m pytest tests/ -x -q
pip install -r requirements.txt
```

## Configuration

All runtime config comes from environment variables via config.py.
--- END EXAMPLE ---

Now generate a similar tech.md for this service:

Service: {service_name}
Repository: {repo_url}

File tree:
{toc}

Key files:
{key_content}

Write the tech.md following the EXACT same structure: Language & Runtime, Core Frameworks & Libraries (table), Infrastructure, Common Commands, Configuration.
Keep it concise. Return ONLY the markdown."""

_STRUCTURE_PROMPT = """You are generating a project structure document for a service. Use EXACTLY this style and format:

--- EXAMPLE (from a real service) ---
# Sentinel — Project Structure

## Top-Level Layout

```
sentinel/
├── incident_app.py          # Entry point
├── requirements.txt         # Dependencies
├── Dockerfile               # Multi-stage build
├── src/                     # Application source code
├── tests/                   # Test suite
├── scripts/                 # Utility scripts
└── config/                  # Runtime config
```

## `src/` — Source Code Organization

| Directory | Purpose |
|-----------|---------|
| `src/agents/` | Domain-specific agents (k8s, gcp, code, knowledge) |
| `src/core/` | Central config, LLM client, rate limiting |
| `src/graph/` | LangGraph pipeline: builders, nodes, routers |
| `src/integrations/` | External service clients |

## Key Architectural Patterns

- **Graph-based pipeline**: Investigation flow is a LangGraph state machine
- **Centralized config**: All env vars flow through config.py
- **Schema-driven outputs**: Pydantic models define all structured data
--- END EXAMPLE ---

Now generate a similar structure.md for this service:

Service: {service_name}
Repository: {repo_url}

File tree:
{toc}

Write the structure.md following the EXACT same format: Top-Level Layout (tree diagram), Source Code Organization (table), Key Architectural Patterns.
Keep it concise. Return ONLY the markdown."""


def _llm_generate_profiles(service_name: str, toc: str, key_content: str, repo_url: str) -> dict[str, str] | None:
    """Generate 3 markdown profile files via LLM. Returns dict of filename → content."""
    try:
        from src.core.llm import invoke_bedrock_raw

        profiles = {}

        # Generate product.md
        product = invoke_bedrock_raw(
            _PRODUCT_PROMPT.format(
                service_name=service_name, repo_url=repo_url,
                toc=toc[:3000], key_content=key_content[:4000],
            ),
            max_tokens=800,
        )
        if product:
            profiles["product.md"] = product.strip()

        # Generate tech.md
        tech = invoke_bedrock_raw(
            _TECH_PROMPT.format(
                service_name=service_name, repo_url=repo_url,
                toc=toc[:3000], key_content=key_content[:4000],
            ),
            max_tokens=800,
        )
        if tech:
            profiles["tech.md"] = tech.strip()

        # Generate structure.md
        structure = invoke_bedrock_raw(
            _STRUCTURE_PROMPT.format(
                service_name=service_name, repo_url=repo_url,
                toc=toc[:4000],
            ),
            max_tokens=800,
        )
        if structure:
            profiles["structure.md"] = structure.strip()

        return profiles if profiles else None

    except Exception as e:
        logger.warning(f"[service_profiler] LLM generation failed: {e}")
        return None


# ── Key File Fetching ─────────────────────────────────────────────────────────

_KEY_FILE_PATTERNS = [
    # Build/config files that reveal tech stack
    "package.json", "build.sbt", "build.gradle", "pom.xml",
    "Cargo.toml", "go.mod", "requirements.txt", "Gemfile",
    "Dockerfile", "docker-compose.yml",
    # App config
    "application.conf", "application.yml", "appsettings.json",
    ".env.example", "config.yaml",
    # Helm/K8s
    "values.yaml", "Chart.yaml",
]


def _fetch_key_files(repo_url: str, branch: str, toc: str) -> str:
    """Fetch a few key files that reveal tech stack and configuration."""
    from src.integrations.gitlab.gitlab import fetch_file

    found_files: list[str] = []
    toc_lower = toc.lower()

    for pattern in _KEY_FILE_PATTERNS:
        if pattern.lower() in toc_lower:
            found_files.append(pattern)
        if len(found_files) >= 4:
            break

    # Also look for main entry point patterns in TOC
    for entry_pattern in ("main.scala", "main.go", "main.py", "index.ts", "app.ts", "Program.cs"):
        if entry_pattern.lower() in toc_lower:
            # Find the actual path from TOC
            for line in toc.split("\n"):
                if entry_pattern.lower() in line.lower():
                    # Extract filename from TOC line
                    parts = line.strip().lstrip("- ").split("]")
                    if len(parts) > 1:
                        found_files.append(parts[-1].strip())
                    break
            if len(found_files) >= 5:
                break

    # Fetch content
    contents: list[str] = []
    for f in found_files[:4]:
        try:
            content = fetch_file(repo_url, f, branch)
            if content and "Error:" not in content[:20]:
                contents.append(f"=== {f} ===\n{content[:2000]}")
        except Exception:
            continue

    return "\n\n".join(contents)


# ── Cache Management ──────────────────────────────────────────────────────────

def _service_dir(service_name: str) -> Path:
    return _CACHE_DIR / service_name


def _save_profiles(service_name: str, profiles: dict[str, str], repo_url: str, commit_sha: str = "") -> None:
    """Save 3 markdown files + metadata to the service cache directory."""
    try:
        svc_dir = _service_dir(service_name)
        svc_dir.mkdir(parents=True, exist_ok=True)

        for filename, content in profiles.items():
            (svc_dir / filename).write_text(content, encoding="utf-8")

        # Save metadata with commit SHA for staleness detection
        meta = {
            "service_name": service_name,
            "repo_url": repo_url,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "commit_sha": commit_sha or "",
            "files": list(profiles.keys()),
        }
        (svc_dir / "_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    except Exception as e:
        logger.warning(f"[service_profiler] save failed: {e}")


def _load_cached(service_name: str) -> dict | None:
    meta_path = _service_dir(service_name) / "_meta.json"
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _has_new_commits(service_name: str, cached_meta: dict) -> bool:
    """Check if the repo has new commits since the profile was built.
    Returns True if rebuild needed, False if cache is still valid.
    """
    cached_sha = cached_meta.get("commit_sha", "")
    if not cached_sha:
        # No SHA stored — use time-based staleness
        return _is_stale(cached_meta)

    repo_url = cached_meta.get("repo_url", "")
    if not repo_url:
        return _is_stale(cached_meta)

    try:
        latest = _get_latest_commit(repo_url, "main")
        if not latest:
            return False  # can't check, assume fresh
        return latest != cached_sha
    except Exception:
        return False  # network error, don't rebuild


def _get_latest_commit(repo_url: str, branch: str = "main") -> str:
    """Get the latest commit SHA on a branch. Returns empty string on failure."""
    try:
        import requests
        from urllib.parse import quote
        from src.core.config import resolve_gitlab_token

        path = repo_url.replace("https://gitlab.com/", "").rstrip("/")
        project_id = quote(path, safe="")
        url = f"https://gitlab.com/api/v4/projects/{project_id}/repository/branches/{branch}"
        headers = {"PRIVATE-TOKEN": resolve_gitlab_token(repo_url)}
        resp = requests.get(url, headers=headers, timeout=5)
        if resp.status_code == 200:
            return resp.json().get("commit", {}).get("id", "")
    except Exception:
        pass
    return ""


def _is_stale(profile: dict) -> bool:
    generated_at = profile.get("generated_at", "")
    if not generated_at:
        return True
    try:
        gen_time = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - gen_time).total_seconds()
        return age > _MAX_AGE_SECONDS
    except Exception:
        return True


# ── S3 Persistence ────────────────────────────────────────────────────────────

def _push_to_s3(service_name: str) -> bool:
    """Upload service profile directory to S3. Non-blocking, never fails."""
    import os
    bucket = os.environ.get("S3_LOG_BUCKET", "")
    if not bucket:
        return False
    try:
        import boto3
        region = os.environ.get("S3_LOG_REGION", "us-east-1")
        profile_name = os.environ.get("S3_LOG_PROFILE", "")
        session = boto3.Session(profile_name=profile_name) if profile_name else boto3.Session()
        s3 = session.client("s3", region_name=region)

        svc_dir = _service_dir(service_name)
        for file_path in svc_dir.iterdir():
            if file_path.is_file():
                s3_key = f"rca-registry/service_profiles/{service_name}/{file_path.name}"
                s3.put_object(
                    Bucket=bucket,
                    Key=s3_key,
                    Body=file_path.read_bytes(),
                    ContentType="application/json" if file_path.suffix == ".json" else "text/markdown",
                )
        logger.info(f"[service_profiler] pushed to S3: {service_name}")
        return True
    except Exception as e:
        logger.warning(f"[service_profiler] S3 push failed: {e}")
        return False


def _pull_from_s3(service_name: str) -> dict | None:
    """Download service profile from S3 to local cache. Returns metadata or None."""
    import os
    bucket = os.environ.get("S3_LOG_BUCKET", "")
    if not bucket:
        return None
    try:
        import boto3
        region = os.environ.get("S3_LOG_REGION", "us-east-1")
        profile_name = os.environ.get("S3_LOG_PROFILE", "")
        session = boto3.Session(profile_name=profile_name) if profile_name else boto3.Session()
        s3 = session.client("s3", region_name=region)

        prefix = f"rca-registry/service_profiles/{service_name}/"
        resp = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
        objects = resp.get("Contents", [])
        if not objects:
            return None

        svc_dir = _service_dir(service_name)
        svc_dir.mkdir(parents=True, exist_ok=True)

        for obj in objects:
            key = obj["Key"]
            filename = key.split("/")[-1]
            data = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            (svc_dir / filename).write_bytes(data)

        logger.info(f"[service_profiler] pulled from S3: {service_name} ({len(objects)} files)")
        return _load_cached(service_name)
    except Exception as e:
        logger.debug(f"[service_profiler] S3 pull failed: {e}")
        return None


def invalidate_profile(service_name: str) -> None:
    """Delete cached profile directory — forces rebuild on next access."""
    import shutil
    svc_dir = _service_dir(service_name)
    if svc_dir.exists():
        shutil.rmtree(svc_dir, ignore_errors=True)
