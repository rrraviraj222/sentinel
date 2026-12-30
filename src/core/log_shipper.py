"""
Log Shipper
============
Uploads local log files to S3 to prevent unbounded local disk growth.

Two modes:
  ship_and_delete(path)        — upload a single file then delete it locally.
                                 Used for per-request debug dumps (gcp_raw, t0, t0_detector).
  rotate_and_ship(path, keep)  — rotate an append-only JSONL file: keep the last `keep`
                                 lines locally, ship the rest to S3.
                                 Used for runs.jsonl, graph_runs.jsonl, audit.jsonl, etc.

S3 key layout:
  s3://<bucket>/<prefix>/gcp_raw/order-service_20260607_100945.jsonl
  s3://<bucket>/<prefix>/t0/order-service_20260607T100313Z.log
  s3://<bucket>/<prefix>/observability/runs/2026/06/07/runs_20260607T100945Z.jsonl

Config (all optional — shipper is a no-op if S3_LOG_BUCKET is not set):
  S3_LOG_BUCKET   — bucket name, e.g. my-rca-logs
  S3_LOG_PREFIX   — key prefix, default: rca-logs
  S3_LOG_REGION   — AWS region for S3, falls back to AWS_REGION
  S3_LOG_PROFILE  — AWS profile for S3 uploads (e.g. bedrock), falls back to default

Usage:
  from src.core.log_shipper import ship_and_delete, rotate_and_ship
"""

from __future__ import annotations

import gzip
import io
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

logger = logging.getLogger("rca")

try:
    from src.core.investigation_id import get_investigation_id
except ImportError:
    def get_investigation_id():
        return None

# ── Config ────────────────────────────────────────────────────────────────────
# All config is read at CALL TIME not import time.
# log_shipper is often imported before dotenv loads — reading at import time
# would always see empty strings and disable shipping silently.

def _cfg_bucket() -> str:
    return os.environ.get("S3_LOG_BUCKET", "")

def _cfg_prefix() -> str:
    return os.environ.get("S3_LOG_PREFIX", "rca-logs")

def _cfg_region() -> str:
    return os.environ.get("S3_LOG_REGION", "") or os.environ.get("AWS_REGION", "us-east-1")

def _cfg_profile() -> str:
    return os.environ.get("S3_LOG_PROFILE", "") or os.environ.get("AWS_BEDROCK_PROFILE", "")

def _cfg_rotate_bytes() -> int:
    return int(os.environ.get("S3_LOG_ROTATE_BYTES", str(5 * 1024 * 1024)))

def _cfg_local_keep() -> int:
    return int(os.environ.get("S3_LOG_LOCAL_KEEP", "200"))

def _cfg_ui_sessions_keep() -> int:
    return int(os.environ.get("UI_SESSIONS_KEEP", "50"))


def _enabled() -> bool:
    return bool(_cfg_bucket())


def _get_s3():
    """Always create a fresh client using the correct AWS profile.
    Falls back to default credentials if no profile set.
    """
    import boto3
    profile = _cfg_profile()
    region = _cfg_region()
    if profile:
        session = boto3.Session(profile_name=profile)
        return session.client("s3", region_name=region)
    return boto3.client("s3", region_name=region)


def _s3_key(local_path: Path) -> str:
    """Build S3 key from local path, adding date partition for JSONL files."""
    name = local_path.name
    parts = local_path.parts

    for segment in ("gcp_raw", "t0_detector", "t0", "audit", "observability"):
        if segment in parts:
            idx = parts.index(segment)
            relative = "/".join(parts[idx:])
            break
    else:
        relative = name

    # Add YYYY/MM/DD partition for append-only JSONL logs being rotated
    if name.endswith(".jsonl"):
        today = datetime.now(timezone.utc).strftime("%Y/%m/%d")
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        stem = local_path.stem
        relative = f"{relative.rsplit('/', 1)[0]}/{today}/{stem}_{ts}.jsonl"

    prefix = _cfg_prefix()
    inv_id = get_investigation_id()
    if inv_id:
        prefix = f"rca-investigations/{inv_id}"
    return f"{prefix}/{relative}"


def _upload(local_path: Path, content: bytes | None = None) -> bool:
    """Upload a file (or bytes) to S3 gzip-compressed. Returns True on success."""
    if not _enabled():
        return False
    try:
        bucket = _cfg_bucket()
        s3 = _get_s3()
        key = _s3_key(local_path)

        raw = local_path.read_bytes() if content is None else content

        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
            gz.write(raw)

        s3.put_object(
            Bucket=bucket,
            Key=key + ".gz",
            Body=buf.getvalue(),
            ContentType="application/x-ndjson",
            ContentEncoding="gzip",
        )
        logger.info(f"[log_shipper] shipped s3://{bucket}/{key}.gz ({len(raw):,} bytes)")
        return True
    except Exception as e:
        error_msg = str(e)
        if "AccessDenied" in error_msg or "s3:PutObject" in error_msg or "not authorized" in error_msg:
            logger.warning(f"[log_shipper] upload failed for {local_path.name}: S3 permission denied (AccessDenied). Logs will remain local. Check S3 bucket policy.")
        else:
            logger.warning(f"[log_shipper] upload failed for {local_path.name}: {error_msg[:150]}")
        return False


# ── Public API ────────────────────────────────────────────────────────────────

def ship_and_delete(path: Path) -> None:
    """Upload a single file to S3 then delete it locally.
    No-op if S3_LOG_BUCKET is not set.
    Never raises.
    """
    if not _enabled():
        return
    try:
        if not path.exists() or path.stat().st_size == 0:
            return
        if _upload(path):
            path.unlink(missing_ok=True)
    except Exception as e:
        logger.warning(f"[log_shipper] ship_and_delete failed for {path.name}: {e}")


def cleanup_stale_logs(max_age_minutes: int = 60) -> None:
    """Ship and delete any log files left behind by interrupted investigations.
    Called on app startup to clean up from previous sessions.
    Targets: logs/t0/, logs/t0_detector/, logs/gcp_raw/
    Never raises.
    """
    import time
    cutoff = time.time() - (max_age_minutes * 60)
    for log_dir in (Path("logs/t0"), Path("logs/t0_detector"), Path("logs/gcp_raw")):
        if not log_dir.exists():
            continue
        for f in log_dir.iterdir():
            if f.name.startswith("_"):  # skip _index.jsonl
                continue
            try:
                if f.stat().st_mtime < cutoff:
                    ship_and_index(f, meta={"stale": True})
                    logger.info(f"[log_shipper] cleaned up stale log: {f.name}")
            except Exception as e:
                logger.warning(f"[log_shipper] stale cleanup failed for {f.name}: {e}")


def ship_and_index(path: Path, meta: dict | None = None) -> "str | None":
    """Upload a single file to S3, delete locally, and append an entry to
    _index.jsonl in the same directory so the file is discoverable without
    listing S3 objects.

    Used for t0/ and t0_detector/ log files.
    Index entry: {file, s3_key, ts, ...meta}
    _index.jsonl stays on disk always — it is never shipped.
    No-op if S3_LOG_BUCKET is not set (file stays on disk as before).
    Never raises.
    """
    if not _enabled():
        return None
    try:
        if not path.exists() or path.stat().st_size == 0:
            return None
        s3_key = _s3_key(path) + ".gz"
        if _upload(path):
            # Append index entry before deleting
            import json as _json
            entry = {
                "file": path.name,
                "s3_key": s3_key,
                "ts": datetime.now(timezone.utc).isoformat(),
                **(meta or {}),
            }
            index_path = path.parent / "_index.jsonl"
            with index_path.open("a", encoding="utf-8") as f:
                f.write(_json.dumps(entry, default=str) + "\n")
            path.unlink(missing_ok=True)
            return s3_key
        return None
    except Exception as e:
        logger.warning(f"[log_shipper] ship_and_index failed for {path.name}: {e}")


def rotate_and_ship(path: Path, keep: int | None = None) -> None:
    """Rotate an append-only JSONL file when it exceeds S3_LOG_ROTATE_BYTES.
    Ships the overflow lines to S3, keeps only the last `keep` lines locally.
    No-op if S3_LOG_BUCKET is not set or file is below the size threshold.
    Never raises.
    """
    if not _enabled():
        return
    try:
        if not path.exists():
            return
        if path.stat().st_size < _cfg_rotate_bytes():
            return  # not big enough yet — skip the read entirely

        _keep = keep if keep is not None else _cfg_local_keep()
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        if len(lines) <= _keep:
            return

        to_ship = lines[:-_keep]
        to_keep = lines[-_keep:]

        shipped = _upload(path, content="".join(to_ship).encode("utf-8"))
        if shipped:
            path.write_text("".join(to_keep), encoding="utf-8")
            logger.info(f"[log_shipper] rotated {path.name}: shipped {len(to_ship)} lines, kept {_keep}")
    except Exception as e:
        logger.warning(f"[log_shipper] rotate_and_ship failed for {path.name}: {e}")




def _ship_old_sessions(directory: Path) -> None:
    """Keep only the last UI_SESSIONS_KEEP session files per user directory.
    Older sessions are shipped to S3 (if configured) then deleted locally.
    _index.json is never shipped — it stays on disk always.
    Never raises.
    """
    try:
        if not directory.exists():
            return
        # Only consider session files, never the index
        files = sorted(
            [f for f in directory.glob("*.json") if f.name != "_index.json"],
            key=lambda f: f.stat().st_mtime
        )
        keep = _cfg_ui_sessions_keep()
        to_evict = files[:-keep] if len(files) > keep else []
        for f in to_evict:
            try:
                if _enabled():
                    # Use ui_sessions/ prefix so _load_from_s3 can find it
                    bucket = _cfg_bucket()
                    s3 = _get_s3()
                    raw = f.read_bytes()
                    import gzip as _gzip
                    buf = __import__('io').BytesIO()
                    with _gzip.GzipFile(fileobj=buf, mode="wb") as gz:
                        gz.write(raw)
                    # Key: rca-logs/ui_sessions/<user_dir>/<session_id>.json.gz
                    s3_key = f"{_cfg_prefix()}/ui_sessions/{directory.name}/{f.name}.gz"
                    s3.put_object(
                        Bucket=bucket, Key=s3_key,
                        Body=buf.getvalue(),
                        ContentType="application/json",
                        ContentEncoding="gzip",
                    )
                    logger.info(f"[log_shipper] archived session s3://{bucket}/{s3_key}")
                f.unlink(missing_ok=True)
            except Exception as e:
                logger.warning(f"[log_shipper] failed to evict session {f.name}: {e}")
        if to_evict:
            logger.info(f"[log_shipper] evicted {len(to_evict)} old sessions from {directory.name}, kept {keep}")
    except Exception as e:
        logger.warning(f"[log_shipper] _ship_old_sessions failed for {directory.name}: {e}")
