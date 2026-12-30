"""Single source of truth for all configuration.
Every setting comes from .env via this file. No other file reads os.environ directly.
"""

import os
from typing import Optional, List, Tuple
from dotenv import load_dotenv

load_dotenv()

if os.environ.get("AWS_PROFILE"):
    os.environ["AWS_PROFILE"] = os.environ["AWS_PROFILE"]

AWS_REGION: str = os.environ.get("AWS_REGION", "eu-west-1")
BEDROCK_REGION: str = os.environ.get("BEDROCK_REGION", "") or AWS_REGION
BEDROCK_MODEL_ID: str = os.environ.get("BEDROCK_MODEL_ID", "")
BEDROCK_BASE_MODEL_ID: str = os.environ.get("BEDROCK_BASE_MODEL_ID", "")
BEDROCK_PROVIDER: str = os.environ.get("BEDROCK_PROVIDER", "anthropic")
BEDROCK_TEMPERATURE: float = float(os.environ.get("BEDROCK_TEMPERATURE", "0"))
BEDROCK_MAX_TOKENS: int = int(os.environ.get("BEDROCK_MAX_TOKENS", "4096"))
BEDROCK_KB_ID: str = os.environ.get("BEDROCK_KB_ID", "")
AWS_BEDROCK_PROFILE: str = os.environ.get("AWS_BEDROCK_PROFILE", "")

GITLAB_TOKEN: str = os.environ.get("GITLAB_TOKEN", "")
GITLAB_REPO_URL: str = os.environ.get("GITLAB_REPO_URL", "")
GITLAB_GROUP_ID: str = os.environ.get("GITLAB_GROUP_ID", "")

_GITLAB_TOKEN_MAP_RAW: str = os.environ.get("GITLAB_TOKEN_MAP", "")

def _parse_token_map() -> List[Tuple[str, str]]:
    """Parse GITLAB_TOKEN_MAP env var into sorted (prefix, token) pairs.
    Format: 'prefix1=ENV_VAR1,prefix2=ENV_VAR2'
    """
    entries: List[Tuple[str, str]] = []
    for chunk in _GITLAB_TOKEN_MAP_RAW.split(","):
        chunk = chunk.strip()
        if "=" not in chunk:
            continue
        prefix, env_var = chunk.split("=", 1)
        token = os.environ.get(env_var.strip(), "")
        if token:
            entries.append((prefix.strip().lower().rstrip("/"), token))
    entries.sort(key=lambda x: len(x[0]), reverse=True)
    return entries

_GITLAB_TOKEN_MAP: List[Tuple[str, str]] = _parse_token_map()

def resolve_gitlab_token(repo_url: str = "") -> str:
    """Resolve the correct GitLab token for a given repo URL.
    Matches the longest group prefix from GITLAB_TOKEN_MAP.
    Falls back to GITLAB_TOKEN if no match.
    """
    if not repo_url or not _GITLAB_TOKEN_MAP:
        return GITLAB_TOKEN
    path = repo_url.lower().replace("https://gitlab.com/", "").rstrip("/")
    for prefix, token in _GITLAB_TOKEN_MAP:
        if path.startswith(prefix + "/") or path == prefix:
            return token
    return GITLAB_TOKEN

CONFLUENCE_EMAIL: str = os.environ.get("CONFLUENCE_EMAIL", "")
CONFLUENCE_TOKEN: str = os.environ.get("CONFLUENCE_TOKEN", "")
CONFLUENCE_BASE_URL: str = os.environ.get("CONFLUENCE_BASE_URL", "")

GCP_PROJECTS: List[str] = [p.strip() for p in os.environ.get("GCP_PROJECTS", "").split(",") if p.strip()]
GCP_TRACE_SCOPES: List[str] = [s.strip() for s in os.environ.get("GCP_TRACE_SCOPES", "").split(",") if s.strip()]
GCLOUD_PATH: str = os.environ.get("GCLOUD_PATH", "gcloud")

DEFAULT_NAMESPACE: str = os.environ.get("DEFAULT_NAMESPACE", "")
EKS_CLUSTER_MAPPING: str = os.environ.get("EKS_CLUSTER_MAPPING", "")

# ── BigQuery Log Source ────────────────────────────────────────────────────────
BQ_DATASET: str = os.environ.get("BQ_DATASET", "MediaPlanningLogs")
BQ_TABLE: str = os.environ.get("BQ_TABLE", "_AllLogs")
BQ_LOGS_ENABLED: bool = os.environ.get("BQ_LOGS_ENABLED", "true").lower() == "true"
BQ_MAX_ROWS: int = int(os.environ.get("BQ_MAX_ROWS", "20000"))

PROMETHEUS_URL: str = os.environ.get("PROMETHEUS_URL", "http://prometheus:9090")

USER_TIMEZONE: str = os.environ.get("USER_TIMEZONE", "UTC")

# ── Pipeline Investigation ─────────────────────────────────────────────────────
PIPELINE_INVESTIGATION_ENABLED: bool = os.environ.get("PIPELINE_INVESTIGATION_ENABLED", "true").lower() == "true"
PIPELINE_DEFAULT_PROJECT: str = os.environ.get("PIPELINE_DEFAULT_PROJECT", "")
PIPELINE_CACHE_TTL_HOURS: int = int(os.environ.get("PIPELINE_CACHE_TTL_HOURS", "24"))

# ── Agent Toggles ──────────────────────────────────────────────────────────────
KNOWLEDGE_AGENT_ENABLED: bool = os.environ.get("KNOWLEDGE_AGENT_ENABLED", "false").lower() == "true"