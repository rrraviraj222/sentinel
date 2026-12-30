"""
T0/T0_Detector Investigation ID Integration
==============================================
Integrates investigation_id tracking into T0 and T0_detector operations.

Automatically organizes T0 results and logs with investigation_id:
  S3: rca-investigations/{inv_id}/t0_results/...
  Local: artifacts/investigations/{inv_id}/t0_...

Usage:
    from src.incidents.t0_investigation_integration import (
        save_t0_result_with_inv_id,
        get_t0_investigation_dir,
        log_t0_with_inv_id,
    )
    
    # Save T0 results
    save_t0_result_with_inv_id("result.json", t0_result_data)
    
    # Get investigation-specific directory
    inv_dir = get_t0_investigation_dir()
"""

import json
import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Optional

def get_t0_investigation_dir() -> Path:
    """Get investigation-specific directory for T0 artifacts.
    
    Returns:
        Path like artifacts/investigations/{inv_id}/t0/
    """
    from src.core.investigation_id import get_investigation_id
    
    inv_id = get_investigation_id()
    if not inv_id:
        return Path("logs/t0")
    
    dir_path = Path("artifacts/investigations") / inv_id / "t0"
    dir_path.mkdir(parents=True, exist_ok=True)
    return dir_path


def get_t0_detector_investigation_dir() -> Path:
    """Get investigation-specific directory for T0_detector artifacts.
    
    Returns:
        Path like artifacts/investigations/{inv_id}/t0_detector/
    """
    from src.core.investigation_id import get_investigation_id
    
    inv_id = get_investigation_id()
    if not inv_id:
        return Path("logs/t0_detector")
    
    dir_path = Path("artifacts/investigations") / inv_id / "t0_detector"
    dir_path.mkdir(parents=True, exist_ok=True)
    return dir_path


def save_t0_result_with_inv_id(filename: str, data: Any) -> bool:
    """Save T0 result to investigation-specific location + S3.
    
    Args:
        filename: Result filename (e.g., "t0_result.json")
        data: Result data (dict or JSON-serializable)
    
    Returns:
        True if saved successfully
    """
    from src.core.investigation_id import get_investigation_id, get_investigation_s3_prefix
    from src.common.logger import get_logger
    
    try:
        logger = get_logger()
        inv_id = get_investigation_id()
        
        # Save locally with investigation_id organization
        local_dir = get_t0_investigation_dir()
        local_path = local_dir / filename
        
        if isinstance(data, str):
            local_path.write_text(data, encoding="utf-8")
            body = data.encode()
        elif isinstance(data, bytes):
            local_path.write_bytes(data)
            body = data
        else:
            content = json.dumps(data, default=str, indent=2)
            local_path.write_text(content, encoding="utf-8")
            body = content.encode()
        
        logger.info(f"[t0_inv] saved result: {local_path}")
        
        # Upload to S3 with investigation_id prefix (if configured)
        if inv_id:
            try:
                import boto3
                bucket = os.environ.get("S3_LOG_BUCKET", "")
                if bucket:
                    s3 = boto3.client("s3", region_name=os.environ.get("S3_LOG_REGION", "eu-west-1"))
                    s3_prefix = get_investigation_s3_prefix()
                    s3_key = f"{s3_prefix}/t0_results/{filename}"
                    
                    s3.put_object(
                        Bucket=bucket,
                        Key=s3_key,
                        Body=body,
                        ContentType="application/json" if filename.endswith(".json") else "text/plain",
                    )
                    logger.info(f"[t0_inv] uploaded S3: s3://{bucket}/{s3_key}")
            except Exception as e:
                logger.warning(f"[t0_inv] S3 upload failed: {e}")
        
        return True
    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[t0_inv] save result failed: {e}")
        return False


def save_t0_detector_log_with_inv_id(filename: str, content: str) -> bool:
    """Save T0_detector log to investigation-specific location + S3.
    
    Args:
        filename: Log filename (e.g., "detector.log")
        content: Log content
    
    Returns:
        True if saved successfully
    """
    from src.core.investigation_id import get_investigation_id, get_investigation_s3_prefix
    from src.common.logger import get_logger
    
    try:
        logger = get_logger()
        inv_id = get_investigation_id()
        
        # Save locally with investigation_id organization
        local_dir = get_t0_detector_investigation_dir()
        local_path = local_dir / filename
        local_path.write_text(content, encoding="utf-8")
        
        logger.info(f"[t0_inv] saved detector log: {local_path}")
        
        # Upload to S3 with investigation_id prefix (if configured)
        if inv_id:
            try:
                import boto3
                import os
                bucket = os.environ.get("S3_LOG_BUCKET", "")
                if bucket:
                    s3 = boto3.client("s3", region_name=os.environ.get("S3_LOG_REGION", "eu-west-1"))
                    s3_prefix = get_investigation_s3_prefix()
                    s3_key = f"{s3_prefix}/t0_detector/{filename}"
                    
                    s3.put_object(
                        Bucket=bucket,
                        Key=s3_key,
                        Body=content.encode(),
                        ContentType="text/plain",
                    )
                    logger.info(f"[t0_inv] uploaded S3: s3://{bucket}/{s3_key}")
            except Exception as e:
                logger.warning(f"[t0_inv] S3 upload failed: {e}")
        
        return True
    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[t0_inv] save log failed: {e}")
        return False


def log_t0_with_inv_id(event_type: str, **kwargs) -> None:
    """Log T0-related event with investigation_id.
    
    Args:
        event_type: Event type (detect, analyze, result, etc)
        **kwargs: Event data
    """
    from src.core.investigation_id import get_investigation_id
    from src.core.investigation_audit import _write_audit
    
    inv_id = get_investigation_id()
    if not inv_id:
        return
    
    _write_audit("t0_event", {
        "event_type": event_type,
        "investigation_id": inv_id,
        **kwargs,
    })


def create_t0_investigation_metadata() -> dict:
    """Create metadata object for T0 result with investigation_id.
    
    Returns:
        Dict with investigation context
    """
    from src.core.investigation_id import (
        get_investigation_id,
        get_investigation_dir,
        investigation_metadata,
    )
    
    return {
        **investigation_metadata(),
        "t0_local_dir": str(get_t0_investigation_dir()),
        "t0_detector_local_dir": str(get_t0_detector_investigation_dir()),
    }


def find_t0_results_for_investigation(inv_id: str) -> list[Path]:
    """Find all T0 results for a specific investigation.
    
    Args:
        inv_id: Investigation ID
    
    Returns:
        List of result file paths
    """
    inv_dir = Path("artifacts/investigations") / inv_id / "t0"
    if not inv_dir.exists():
        return []
    
    return sorted(inv_dir.glob("*.json"))


def find_t0_detector_logs_for_investigation(inv_id: str) -> list[Path]:
    """Find all T0_detector logs for a specific investigation.
    
    Args:
        inv_id: Investigation ID
    
    Returns:
        List of log file paths
    """
    inv_dir = Path("artifacts/investigations") / inv_id / "t0_detector"
    if not inv_dir.exists():
        return []
    
    return sorted(inv_dir.glob("*.log"))


def export_t0_investigation(inv_id: str) -> dict:
    """Export all T0/T0_detector data for an investigation.
    
    Args:
        inv_id: Investigation ID
    
    Returns:
        Dict with all T0 results and detector logs
    """
    import os
    
    results = {}
    
    # Find T0 results
    t0_files = find_t0_results_for_investigation(inv_id)
    for f in t0_files:
        try:
            results[f"t0_result_{f.stem}"] = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    
    # Find T0_detector logs
    detector_files = find_t0_detector_logs_for_investigation(inv_id)
    for f in detector_files:
        try:
            results[f"detector_log_{f.stem}"] = f.read_text(encoding="utf-8")
        except Exception:
            pass
    
    return results
