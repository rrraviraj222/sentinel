"""
User Context Memory
=====================
Per-user persistent memory for defaults, aliases, and environment preferences.
Storage: artifacts/user_memory/{user_id}.json

This is the SINGLE source of truth for all per-user state:
- Environment (namespace, region, cluster)
- Service aliases (user-confirmed mappings)
- Preferences
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from src.common.logger import get_logger

logger = get_logger()

MEMORY_DIR = Path("artifacts/user_memory")
_SERVICE_ENV_PATH = Path("artifacts/user_memory/_service_environments.json")


def _safe_filename(user_id: str) -> str:
    return re.sub(r'[^\w\-.]', '_', user_id.lower().strip()) or "default"


def _memory_path(user_id: str, email: str = "") -> Path:
    """Return memory file path. Email preferred (per-user), numeric ID as fallback."""
    key = email or user_id
    return MEMORY_DIR / f"{_safe_filename(key)}.json"


def load_user_memory(user_id: str, email: str = "") -> dict:
    """Load user memory. Returns empty structure if not found."""
    path = _memory_path(user_id, email)
    if not path.exists():
        # Backward compat: check numeric user_id file
        old_path = MEMORY_DIR / f"{_safe_filename(user_id)}.json"
        if email and old_path.exists() and old_path != path:
            # Migrate: rename to email-based path
            try:
                old_path.rename(path)
            except Exception as e:
                logger.warning(f"[USER MEMORY] migration rename failed: {e}")
        if not path.exists():
            return _empty_memory(user_id, email)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("user_id", user_id)
        data.setdefault("email", email)
        return data
    except Exception as e:
        logger.warning(f"[USER MEMORY] read failed: {e}")
        return _empty_memory(user_id, email)


def save_user_memory(user_id: str, memory: dict, email: str = "") -> None:
    """Persist user memory. Never raises."""
    try:
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        path = _memory_path(user_id, email)
        memory["updated_at"] = datetime.now(timezone.utc).isoformat()
        path.write_text(json.dumps(memory, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning(f"[USER MEMORY] Write failed: {e}")


def update_user_environment(user_id: str, region: str, cluster: str, namespace: str, email: str = "") -> None:
    """Update user's last and default environment."""
    memory = load_user_memory(user_id, email)
    env = {"region": region, "cluster": cluster, "namespace": namespace}
    memory["last_environment"] = env
    if not memory.get("default_environment", {}).get("namespace"):
        memory["default_environment"] = env
    save_user_memory(user_id, memory, email)
    logger.info(f"[USER MEMORY] env: {region}/{cluster}/{namespace} for user={user_id}")


# ── Environment memory (unified) ──────────────────────────────────────────────

def get_user_environment(user_id: str, email: str = "") -> dict:
    """Return last confirmed environment for a user from their memory file."""
    memory = load_user_memory(user_id, email)
    return memory.get("last_environment", {})


def save_user_environment(user_id: str, env: dict, email: str = "") -> None:
    """Persist environment context into user's memory file."""
    memory = load_user_memory(user_id, email)
    memory["last_environment"] = {
        "cloud": env.get("cloud", ""),
        "region": env.get("region", ""),
        "cluster": env.get("cluster", ""),
        "namespace": env.get("namespace", ""),
        "confidence": env.get("confidence", 0.0),
        "source": env.get("source", ""),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if not memory.get("default_environment", {}).get("namespace"):
        memory["default_environment"] = memory["last_environment"]
    save_user_memory(user_id, memory, email)
    logger.info(f"[USER MEMORY] env saved: namespace={env.get('namespace')} for user={user_id}")


# ── Service environment (cross-user, shared) ──────────────────────────────────

def get_service_environment(service: str) -> dict:
    """Return last known environment for a service (cross-user)."""
    store = _load_service_store()
    return store.get(service.lower().strip(), {})


def save_service_environment(service: str, env: dict) -> None:
    """Persist environment where a service was last seen."""
    store = _load_service_store()
    store[service.lower().strip()] = {
        **{k: v for k, v in env.items() if k != "updated_at"},
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_service_store(store)


def _load_service_store() -> dict:
    if not _SERVICE_ENV_PATH.exists():
        return {}
    try:
        return json.loads(_SERVICE_ENV_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"[USER MEMORY] service store read failed: {e}")
        return {}


def _save_service_store(store: dict) -> None:
    try:
        _SERVICE_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
        _SERVICE_ENV_PATH.write_text(json.dumps(store, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning(f"[SERVICE ENV] write failed: {e}")


# ── Aliases ───────────────────────────────────────────────────────────────────

def save_user_alias(user_id: str, alias: str, canonical: str, resolved: dict, email: str = "") -> None:
    """Save a user-confirmed service alias."""
    memory = load_user_memory(user_id, email)
    key = alias.lower().strip()
    memory.setdefault("service_aliases", {})[key] = {
        "canonical_service_name": canonical,
        "resolved_k8s_name": resolved.get("resolved_k8s_name", canonical),
        "resolved_gcp_names": resolved.get("resolved_gcp_names", []),
        "resolved_gitlab_name": resolved.get("resolved_gitlab_name", ""),
        "validated_by_user": True,
        "times_used": memory.get("service_aliases", {}).get(key, {}).get("times_used", 0) + 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    save_user_memory(user_id, memory, email)
    logger.info(f"[USER MEMORY] alias saved: '{alias}' -> '{canonical}' for user={user_id}")


def get_user_alias(user_id: str, service_input: str, email: str = "") -> dict | None:
    """Check if user has a confirmed alias for this input."""
    memory = load_user_memory(user_id, email)
    aliases = memory.get("service_aliases", {})
    entry = aliases.get(service_input.lower().strip())
    if entry:
        entry["times_used"] = entry.get("times_used", 0) + 1
        save_user_memory(user_id, memory, email)
        return entry
    return None


def _empty_memory(user_id: str, email: str = "") -> dict:
    return {
        "user_id": user_id,
        "email": email,
        "default_environment": {},
        "last_environment": {},
        "service_aliases": {},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
