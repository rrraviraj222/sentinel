"""
Registry S3 Persistence
=========================
Saves/loads service_registry.json to S3 so it survives pod restarts.

Usage:
    from src.pipeline.registry_s3 import upload_registry, download_registry, sync_registry

    upload_registry()          # push local -> S3
    download_registry()        # pull S3 -> local (if local missing or older)
    sync_registry()            # merge: pull S3, keep user edits, fill gaps from fresh build

Config (.env):
    S3_LOG_BUCKET=your-bucket
    S3_LOG_REGION=us-east-1
    S3_REGISTRY_PREFIX=rca-registry   (defaults to 'rca-registry')
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from src.common.logger import get_logger

logger = get_logger()

REGISTRY_PATH = Path("data/service_registry.json")
_S3_KEY = "rca-registry/service_registry.json"


def _bucket() -> str:
    return os.environ.get("S3_LOG_BUCKET", "")


def _region() -> str:
    return os.environ.get("S3_LOG_REGION", "us-east-1")


def _get_s3_client():
    if not _bucket():
        return None
    import boto3
    return boto3.client("s3", region_name=_region())


def upload_registry() -> bool:
    """Upload local registry to S3. Returns True on success."""
    if not _bucket() or not REGISTRY_PATH.exists():
        return False
    try:
        s3 = _get_s3_client()
        s3.put_object(
            Bucket=_bucket(),
            Key=_S3_KEY,
            Body=REGISTRY_PATH.read_bytes(),
            ContentType="application/json",
        )
        logger.info(f"[registry_s3] uploaded to s3://{_bucket()}/{_S3_KEY}")
        return True
    except Exception as e:
        logger.warning(f"[registry_s3] upload failed: {e}")
        return False


def download_registry() -> bool:
    """Download registry from S3 to local. Returns True if downloaded."""
    if not _bucket():
        return False
    try:
        s3 = _get_s3_client()
        resp = s3.get_object(Bucket=_bucket(), Key=_S3_KEY)
        data = resp["Body"].read()
        json.loads(data)
        REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        REGISTRY_PATH.write_bytes(data)
        logger.info(f"[registry_s3] downloaded from s3://{_bucket()}/{_S3_KEY}")
        return True
    except Exception as e:
        logger.warning(f"[registry_s3] download failed: {e}")
        return False


def sync_registry() -> bool:
    """
    Merge S3 registry with local:
    - Pull S3 version
    - For each service: keep user-edited fields (gcp, gitlab_service, gitlab_cicd)
    - Fresh build fills in components, metric_profile, etc.

    Call this at start of setup_fresh BEFORE building the registry.
    """
    if not _bucket():
        return False
    try:
        s3 = _get_s3_client()
        resp = s3.get_object(Bucket=_bucket(), Key=_S3_KEY)
        s3_data = json.loads(resp["Body"].read())
    except Exception as e:
        logger.info(f"[registry_s3] no S3 registry to sync: {e}")
        return False

    # If local exists, merge user edits from S3 into local
    if REGISTRY_PATH.exists():
        local_data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    else:
        local_data = {}

    # User-editable fields to preserve from S3
    _USER_FIELDS = ("gcp", "gitlab_service", "gitlab_cicd")

    merged_count = 0
    for ns, ns_data in s3_data.items():
        if ns.startswith("_") or not isinstance(ns_data, dict):
            continue
        s3_services = ns_data.get("services", {})
        if ns not in local_data:
            local_data[ns] = ns_data
            merged_count += len(s3_services)
            continue
        local_services = local_data[ns].get("services", {})
        for svc_name, s3_svc in s3_services.items():
            if svc_name not in local_services:
                local_services[svc_name] = s3_svc
                merged_count += 1
            else:
                # Merge user-edited fields from S3 if local is empty
                local_svc = local_services[svc_name]
                for field in _USER_FIELDS:
                    s3_val = s3_svc.get(field)
                    local_val = local_svc.get(field)
                    if s3_val and not local_val:
                        local_svc[field] = s3_val
                        merged_count += 1
                    elif isinstance(s3_val, list) and isinstance(local_val, list):
                        # Merge lists (e.g. gcp names)
                        combined = list(set(local_val + s3_val))
                        if combined != local_val:
                            local_svc[field] = combined
                            merged_count += 1

    if merged_count:
        REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
        REGISTRY_PATH.write_text(json.dumps(local_data, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info(f"[registry_s3] synced {merged_count} fields from S3")

    return merged_count > 0
