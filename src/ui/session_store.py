"""
Session Store
==============
Manages chat session persistence for the Streamlit UI.

Storage layout:
  S3: S3_LOG_BUCKET/ui_sessions/<email>/
    _index.json          — authoritative index of ALL sessions (id, title, created_at)
                           single source of truth, never local
    <session_id>.json    — full session (messages, states)
                           stored in S3 directly

  Local: artifacts/ui_sessions/<email>/
    <session_id>.json    — recent sessions cached locally for fast load
                           old sessions deleted to save disk space

Index is always read from S3 (reliable, survives pod crashes).
Session data tries S3 first, falls back to local for offline mode.

Backward compat: existing sessions under numeric user_id dirs still work.
"""

import json
import uuid
import os
from datetime import datetime, timezone
from pathlib import Path

try:
    from src.core.investigation_id import get_investigation_id
except ImportError:
    def get_investigation_id():
        return None

SESSIONS_DIR = Path(__file__).resolve().parent.parent.parent / "artifacts" / "ui_sessions"

def _get_s3_client():
    """Get S3 client for session storage."""
    import boto3
    profile = os.environ.get("S3_LOG_PROFILE", "") or os.environ.get("AWS_BEDROCK_PROFILE", "")
    region = os.environ.get("S3_LOG_REGION", "") or os.environ.get("AWS_REGION", "us-east-1")
    if profile:
        session = boto3.Session(profile_name=profile)
        return session.client("s3", region_name=region)
    return boto3.client("s3", region_name=region)

def _get_s3_config():
    """Get S3 bucket and prefix for sessions."""
    bucket = os.environ.get("S3_LOG_BUCKET", "")
    prefix = os.environ.get("S3_LOG_PREFIX", "rca-logs")
    return bucket, prefix

def _s3_enabled() -> bool:
    """Check if S3 is configured."""
    bucket, _ = _get_s3_config()
    return bool(bucket)


def _user_dir(user_id: str = "", email: str = "") -> Path:
    """Return user-scoped session directory.
    Prefer email (human-readable, per-user isolation).
    Fall back to user_id (numeric) for backward compat.
    """
    key = email or user_id
    if key and key not in ("", "anonymous", "default"):
        # Sanitize email for use as directory name
        safe = key.replace("@", "_at_").replace("/", "_")
        return SESSIONS_DIR / safe
    return SESSIONS_DIR


def _ensure_dir(user_id: str = "", email: str = ""):
    _user_dir(user_id, email).mkdir(parents=True, exist_ok=True)


# ── Index helpers ─────────────────────────────────────────────────────────────

def _read_index_from_s3(user_id: str = "", email: str = "") -> list[dict]:
    """Read session index from S3 first, then local as fallback."""
    # Try S3 first if enabled
    if _s3_enabled():
        try:
            bucket, prefix = _get_s3_config()
            s3 = _get_s3_client()
            safe_email = email.replace("@", "_at_").replace("/", "_") if email else str(user_id)
            s3_key = f"{prefix}/ui_sessions/{safe_email}/_index.json"
            resp = s3.get_object(Bucket=bucket, Key=s3_key)
            return json.loads(resp["Body"].read().decode("utf-8"))
        except Exception:
            pass
    
    # Fall back to local
    path = _user_dir(user_id, email) / "_index.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _write_index_to_s3(entries: list[dict], user_id: str = "", email: str = ""):
    """Write session index to S3. Falls back to local if S3 disabled."""
    try:
        if _s3_enabled():
            bucket, prefix = _get_s3_config()
            s3 = _get_s3_client()
            safe_email = email.replace("@", "_at_").replace("/", "_") if email else str(user_id)
            s3_key = f"{prefix}/ui_sessions/{safe_email}/_index.json"
            index_json = json.dumps(entries, default=str)
            s3.put_object(
                Bucket=bucket,
                Key=s3_key,
                Body=index_json.encode("utf-8"),
                ContentType="application/json",
            )
    except Exception:
        pass
    
    # Always save locally as backup
    _ensure_dir(user_id, email)
    path = _user_dir(user_id, email) / "_index.json"
    path.write_text(json.dumps(entries, default=str), encoding="utf-8")


def _upsert_index(session: dict, user_id: str = "", email: str = ""):
    """Add or update a session entry in the index (S3-primary)."""
    entries = _read_index_from_s3(user_id, email)
    entry = {
        "id": session["id"],
        "title": session.get("title", "New Chat"),
        "created_at": session.get("created_at", ""),
        "message_count": len(session.get("messages", [])),
    }
    existing = {e["id"]: i for i, e in enumerate(entries)}
    if session["id"] in existing:
        entries[existing[session["id"]]] = entry
    else:
        entries.append(entry)
    _write_index_to_s3(entries, user_id, email)


# ── Public API ────────────────────────────────────────────────────────────────

def create_session(user_id: str = "", email: str = "") -> dict:
    _ensure_dir(user_id, email)
    session = {
        "id": str(uuid.uuid4()),
        "user_id": user_id,
        "email": email,
        "title": "New Chat",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "messages": [],
        "investigation_ids": [],  # Track all investigations in this session
        "states": [],
        "metrics": [],
    }
    _save(session, user_id, email)
    return session


def list_sessions(user_id: str = "", email: str = "") -> list[dict]:
    """List all sessions from S3 index — reliable, survives pod crashes.
    Index is single source of truth in S3.
    """
    # Read index from S3 (authoritative)
    entries = _read_index_from_s3(user_id, email)
    return sorted(entries, key=lambda s: s.get("created_at", ""), reverse=True)


def load_session(session_id: str, user_id: str = "", email: str = "") -> dict | None:
    """Load a session. Tries S3 first, then falls back to local disk."""
    _ensure_dir(user_id, email)
    
    # 1. Try S3 first if enabled
    if _s3_enabled():
        try:
            bucket, prefix = _get_s3_config()
            s3 = _get_s3_client()
            safe_email = email.replace("@", "_at_").replace("/", "_") if email else str(user_id)
            s3_key = f"{prefix}/ui_sessions/{safe_email}/{session_id}.json"
            resp = s3.get_object(Bucket=bucket, Key=s3_key)
            return json.loads(resp["Body"].read().decode("utf-8"))
        except Exception:
            pass
    
    # 2. Check local disk (backward compat)
    path = _user_dir(user_id, email) / f"{session_id}.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None

    # 3. Backward compat: check numeric user_id dir
    if user_id and user_id not in ("anonymous", "default"):
        fallback = SESSIONS_DIR / str(user_id) / f"{session_id}.json"
        if fallback.exists():
            try:
                return json.loads(fallback.read_text(encoding="utf-8"))
            except Exception:
                pass

    # 4. Check shared dir (legacy)
    legacy = SESSIONS_DIR / f"{session_id}.json"
    if legacy.exists():
        try:
            return json.loads(legacy.read_text(encoding="utf-8"))
        except Exception:
            pass

    return None


def save_message(session_id: str, role: str, content: str, state: dict | None = None,
                 metrics: dict | None = None, user_id: str = "", email: str = "",
                 result_state: dict | None = None):
    session = load_session(session_id, user_id, email)
    if not session:
        return
    msg: dict = {
        "role": role,
        "content": content,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    
    # Track investigation_id for this message
    inv_id = get_investigation_id()
    if inv_id and role == "assistant":
        msg["investigation_id"] = inv_id
        if inv_id not in session.get("investigation_ids", []):
            session.setdefault("investigation_ids", []).append(inv_id)
    
    if state:
        msg["result_state"] = state
    elif result_state:
        _REPLAY_KEYS = (
            "k8s_findings", "gcp_findings", "code_findings", "knowledge_findings",
            "target_domain", "router_classified_domain", "routing_mode",
            "_query_classification", "direct_answer", "final_answer",
            "rca_report", "final_rca", "final_markdown", "final_md",
            "needs_escalation", "reason", "escalation_card_shown",
            "direct_escalation_required", "investigation_mode", "completed_nodes",
            "metrics", "active_service", "active_namespace", "active_time_range",
            "established_facts", "conversation_context",
        )
        msg["result_state"] = {k: result_state[k] for k in _REPLAY_KEYS if k in result_state}
    session["messages"].append(msg)
    if state:
        session["states"].append(state)
    if metrics:
        session.setdefault("metrics", []).append(metrics)
    if role == "user" and session.get("title") == "New Chat":
        session["title"] = content[:50] + ("..." if len(content) > 50 else "")
    _save(session, user_id, email)


def rename_session(session_id: str, title: str, user_id: str = "", email: str = ""):
    session = load_session(session_id, user_id, email)
    if not session:
        return
    session["title"] = title
    _save(session, user_id, email)


def delete_session(session_id: str, user_id: str = "", email: str = ""):
    path = _user_dir(user_id, email) / f"{session_id}.json"
    if path.exists():
        path.unlink(missing_ok=True)
    # Remove from S3 index
    entries = _read_index_from_s3(user_id, email)
    entries = [e for e in entries if e["id"] != session_id]
    _write_index_to_s3(entries, user_id, email)


def get_last_state(session_id: str, user_id: str = "", email: str = "") -> dict:
    session = load_session(session_id, user_id, email)
    if session and session.get("states"):
        return session["states"][-1]
    return {}


# ── Internal ──────────────────────────────────────────────────────────────────

def _save(session: dict, user_id: str = "", email: str = ""):
    uid = user_id or session.get("user_id", "")
    em = email or session.get("email", "")
    _ensure_dir(uid, em)
    
    # Limit state history to last 5 to prevent file bloat
    if len(session.get("states", [])) > 5:
        session["states"] = session["states"][-5:]
    
    session_json = json.dumps(session, default=str, indent=2)
    
    # Always save locally first (reliable, survives S3 failures)
    path = _user_dir(uid, em) / f"{session['id']}.json"
    path.write_text(session_json, encoding="utf-8")
    
    # Also save to S3 if enabled (for cross-pod persistence)
    if _s3_enabled():
        try:
            bucket, prefix = _get_s3_config()
            s3 = _get_s3_client()
            safe_email = em.replace("@", "_at_").replace("/", "_") if em else str(uid)
            s3_key = f"{prefix}/ui_sessions/{safe_email}/{session['id']}.json"
            s3.put_object(
                Bucket=bucket,
                Key=s3_key,
                Body=session_json.encode("utf-8"),
                ContentType="application/json",
            )
        except Exception:
            pass
    
    _upsert_index(session, uid, em)
    try:
        from src.core.log_shipper import _ship_old_sessions
        _ship_old_sessions(_user_dir(uid, em))
    except Exception:
        pass


def cleanup_old_local_sessions(user_dir, keep_recent=20, age_minutes=120):
    """Delete old local session files to save disk space.
    Keep only recent 20 sessions or sessions < 2 hours old.
    Old sessions remain in S3.
    """
    try:
        from datetime import datetime, timedelta
        
        sessions = list(user_dir.glob("*.json"))
        
        if not sessions:
            return
        
        # Sort by modification time (newest first)
        sessions.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        
        # Keep 20 most recent sessions
        sessions_to_check = sessions[keep_recent:]
        
        now = datetime.now()
        
        for old_session in sessions_to_check:
            try:
                mtime = datetime.fromtimestamp(old_session.stat().st_mtime)
                age = now - mtime
                age_minutes_actual = age.total_seconds() / 60
                
                # Delete if older than age_minutes (default 2 hours)
                if age_minutes_actual > age_minutes:
                    old_session.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


def load_rca_from_disk(investigation_id: str) -> dict | None:
    """Load RCA by investigation ID. Checks local cache first, falls back to S3."""
    try:
        from src.storage.rca_store import load_rca
        return load_rca(investigation_id)
    except Exception:
        pass
    return None


def _load_from_s3(session_id: str, user_id: str = "", email: str = "") -> dict | None:
    """Fetch a session from S3 if it was shipped there. Returns None if not found."""
    try:
        from src.core.log_shipper import _cfg_bucket, _cfg_prefix, _cfg_profile, _cfg_region, _enabled
        if not _enabled():
            return None
        import boto3
        import gzip as _gzip

        key_base = email or user_id or "anonymous"
        safe = key_base.replace("@", "_at_").replace("/", "_")
        s3_key = f"{_cfg_prefix()}/ui_sessions/{safe}/{session_id}.json.gz"

        profile = _cfg_profile()
        region = _cfg_region()
        if profile:
            s3 = boto3.Session(profile_name=profile).client("s3", region_name=region)
        else:
            s3 = boto3.client("s3", region_name=region)

        resp = s3.get_object(Bucket=_cfg_bucket(), Key=s3_key)
        data = _gzip.decompress(resp["Body"].read())
        return json.loads(data.decode("utf-8"))
    except Exception:
        pass
    return None
