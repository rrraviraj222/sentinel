"""
RCA Store
==========
Saves and loads RCA investigation results.

Strategy:
- S3 is primary storage (persists across deploys)
- Local disk is a cache with 1-day TTL (fast access for frontend)
- On load: check local cache first, fall back to S3
- Cleanup: delete local files older than 1 day
"""
import json
import time
from pathlib import Path
from datetime import datetime
import os

try:
    from src.core.investigation_id import get_investigation_id
except ImportError:
    def get_investigation_id():
        return None

BASE_DIR = Path("artifacts/rca_history")
BASE_DIR.mkdir(parents=True, exist_ok=True)

# Local cache TTL: 1 day (in seconds)
_CACHE_TTL_SECONDS = 86400


def _get_s3_client():
    """Get S3 client for RCA storage."""
    import boto3
    profile = os.environ.get("S3_LOG_PROFILE", "") or os.environ.get("AWS_BEDROCK_PROFILE", "")
    region = os.environ.get("S3_LOG_REGION", "") or os.environ.get("AWS_REGION", "us-east-1")
    if profile:
        session = boto3.Session(profile_name=profile)
        return session.client("s3", region_name=region)
    return boto3.client("s3", region_name=region)


def _get_s3_config():
    """Get S3 bucket and prefix for RCA storage."""
    bucket = os.environ.get("S3_LOG_BUCKET", "")
    prefix = os.environ.get("S3_LOG_PREFIX", "rca-logs")
    return bucket, prefix


def _s3_enabled() -> bool:
    """Check if S3 is configured."""
    bucket, _ = _get_s3_config()
    return bool(bucket)


def save_rca(incident_id: str, payload: dict) -> str:
    """Save RCA to S3 (primary) and local cache (fast access)."""
    inv_id = get_investigation_id()

    # Use investigation_id as filename if set
    if inv_id:
        filename = f"{inv_id}.json"
    else:
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        safe_id = incident_id.split(":")[-1] if ":" in incident_id else incident_id
        safe_id = safe_id.replace("/", "_").replace("\\", "_")
        filename = f"{safe_id}_{timestamp}.json"

    rca_json = json.dumps(payload, indent=2, default=str)

    # 1. Save to local cache (frontend needs immediate access)
    path = BASE_DIR / filename
    path.write_text(rca_json, encoding="utf-8")

    # 2. Save to S3 (primary persistent storage)
    if _s3_enabled():
        try:
            bucket, prefix = _get_s3_config()
            s3 = _get_s3_client()
            s3_key = f"{prefix}/rca_history/{filename}"
            s3.put_object(
                Bucket=bucket,
                Key=s3_key,
                Body=rca_json.encode("utf-8"),
                ContentType="application/json",
            )
        except Exception:
            pass

    # 3. Cleanup old local cache files (older than TTL)
    _cleanup_local_cache()

    return str(path)


def load_rca(investigation_id: str) -> dict | None:
    """Load RCA by investigation ID. Checks local cache first, falls back to S3."""
    if not investigation_id:
        return None

    filename = f"{investigation_id}.json"

    # 1. Check local cache first (fast)
    local_path = BASE_DIR / filename
    if local_path.exists():
        try:
            return json.loads(local_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    # 2. Fall back to S3
    if _s3_enabled():
        try:
            bucket, prefix = _get_s3_config()
            s3 = _get_s3_client()
            s3_key = f"{prefix}/rca_history/{filename}"
            resp = s3.get_object(Bucket=bucket, Key=s3_key)
            data = json.loads(resp["Body"].read())
            # Cache locally for future fast access
            local_path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
            return data
        except Exception:
            pass

    return None


def load_recent_rcas(limit: int = 20) -> list:
    """Load recent RCAs from local cache."""
    files = sorted(
        BASE_DIR.glob("*.json"),
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )[:limit]

    results = []
    for path in files:
        try:
            results.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            continue

    return results


def _cleanup_local_cache() -> None:
    """Delete local RCA cache files older than TTL (1 day)."""
    try:
        cutoff = time.time() - _CACHE_TTL_SECONDS
        for path in BASE_DIR.glob("*.json"):
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
    except Exception:
        pass
