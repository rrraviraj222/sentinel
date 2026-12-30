"""
Config S3 Persistence
=========================
Saves/loads incident_config.json to S3 so user edits survive pod restarts
and redeployments.

Flow:
    1. On app start: download from S3 → local (if local missing or older)
    2. On user edit (Signal Config UI): save local + upload to S3 in background
    3. On deploy (post-deploy): download from S3 → merge with defaults

Usage:
    from src.pipeline.config_s3 import upload_config, download_config, sync_config

    upload_config()     # push local -> S3
    download_config()   # pull S3 -> local
    sync_config()       # merge: S3 overrides win over local

Config (.env):
    S3_LOG_BUCKET=your-bucket
    S3_LOG_REGION=us-east-1
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from src.common.logger import get_logger

logger = get_logger()

CONFIG_PATH = Path("config/incident_config.json")
SERVICE_REPOS_PATH = Path("config/service_repos.json")
_S3_KEY = "rca-registry/incident_config.json"
_S3_SERVICE_REPOS_KEY = "rca-registry/service_repos.json"


def _bucket() -> str:
    return os.environ.get("S3_LOG_BUCKET", "")


def _region() -> str:
    return os.environ.get("S3_LOG_REGION", "us-east-1")


def _get_s3_client():
    if not _bucket():
        return None
    import boto3
    return boto3.client("s3", region_name=_region())


def upload_config() -> bool:
    """Upload local incident_config.json to S3. Returns True on success."""
    if not _bucket() or not CONFIG_PATH.exists():
        return False
    try:
        s3 = _get_s3_client()
        s3.put_object(
            Bucket=_bucket(),
            Key=_S3_KEY,
            Body=CONFIG_PATH.read_bytes(),
            ContentType="application/json",
        )
        logger.info(f"[config_s3] uploaded to s3://{_bucket()}/{_S3_KEY}")
        return True
    except Exception as e:
        logger.warning(f"[config_s3] upload failed: {e}")
        return False


def download_config() -> bool:
    """Download incident_config.json from S3 to local. Returns True if downloaded."""
    if not _bucket():
        return False
    try:
        s3 = _get_s3_client()
        resp = s3.get_object(Bucket=_bucket(), Key=_S3_KEY)
        data = resp["Body"].read()
        # Validate it's valid JSON
        json.loads(data)
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_bytes(data)
        logger.info(f"[config_s3] downloaded from s3://{_bucket()}/{_S3_KEY}")
        # Reload config caches
        try:
            from src.incidents.incident_config import reload
            reload()
        except Exception:
            pass
        return True
    except Exception as e:
        logger.warning(f"[config_s3] download failed: {e}")
        return False


def sync_config() -> bool:
    """
    Merge S3 config with local:
    - S3 version is the source of truth for user edits
    - If local has keys that S3 doesn't, keep them (forward compatibility)
    - If S3 has keys that local doesn't, add them (user edits from previous deploy)

    Call this at app start or after a deployment.
    """
    if not _bucket():
        return False
    try:
        s3 = _get_s3_client()
        resp = s3.get_object(Bucket=_bucket(), Key=_S3_KEY)
        s3_data = json.loads(resp["Body"].read())
    except Exception as e:
        logger.debug(f"[config_s3] no S3 config to sync: {e}")
        return False

    # Load local if exists
    local_data = {}
    if CONFIG_PATH.exists():
        try:
            local_data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            local_data = {}

    # Merge: S3 wins for signal_weights and signal_priority (user edits)
    # Local wins for anything else (new defaults from code)
    merged = dict(local_data)

    # S3 user edits override local for these sections
    _USER_SECTIONS = ("signal_weights", "signal_priority", "signal_roles", "boost_overrides", "source_weights")
    for section in _USER_SECTIONS:
        if section in s3_data:
            if section not in merged:
                merged[section] = s3_data[section]
            else:
                # Merge at key level: S3 values override local
                if isinstance(s3_data[section], dict) and isinstance(merged[section], dict):
                    merged[section].update(s3_data[section])
                else:
                    merged[section] = s3_data[section]

    # Write merged result
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(f"[config_s3] synced config from S3")

    # Reload caches
    try:
        from src.incidents.incident_config import reload
        reload()
    except Exception:
        pass

    # Also sync service_repos.json (repo URL mappings)
    sync_service_repos()

    return True


# ── Service Repos S3 Persistence ─────────────────────────────────────────────
# Same pattern as incident_config: S3 is source of truth for user edits.

def upload_service_repos() -> bool:
    """Upload local service_repos.json to S3. Returns True on success."""
    if not _bucket() or not SERVICE_REPOS_PATH.exists():
        return False
    try:
        s3 = _get_s3_client()
        s3.put_object(
            Bucket=_bucket(),
            Key=_S3_SERVICE_REPOS_KEY,
            Body=SERVICE_REPOS_PATH.read_bytes(),
            ContentType="application/json",
        )
        logger.info(f"[config_s3] service_repos uploaded to s3://{_bucket()}/{_S3_SERVICE_REPOS_KEY}")
        return True
    except Exception as e:
        logger.warning(f"[config_s3] service_repos upload failed: {e}")
        return False


def sync_service_repos() -> bool:
    """
    Merge S3 service_repos.json with local:
    - S3 has user-edited URLs (source of truth for manual overrides)
    - Local has auto-discovered repos (from setup_fresh.py)
    - Merge: S3 values override local for existing keys (user wins)
    - Local-only keys are kept (new discoveries)
    """
    if not _bucket():
        return False
    try:
        s3 = _get_s3_client()
        resp = s3.get_object(Bucket=_bucket(), Key=_S3_SERVICE_REPOS_KEY)
        s3_data = json.loads(resp["Body"].read())
    except Exception as e:
        logger.debug(f"[config_s3] no S3 service_repos to sync: {e}")
        return False

    # Load local
    local_data = {}
    if SERVICE_REPOS_PATH.exists():
        try:
            local_data = json.loads(SERVICE_REPOS_PATH.read_text(encoding="utf-8"))
        except Exception:
            local_data = {}

    # Merge: S3 overrides local for same service name (user edits win)
    merged = dict(local_data)
    merged.update(s3_data)

    SERVICE_REPOS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SERVICE_REPOS_PATH.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info(f"[config_s3] service_repos synced from S3 ({len(s3_data)} entries from S3, {len(merged)} total)")

    # Clear gitlab module cache so it picks up new URLs
    try:
        from src.integrations.gitlab.gitlab import _load_service_map
        _load_service_map()
    except Exception:
        pass

    return True
