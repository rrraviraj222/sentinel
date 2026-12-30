"""
Investigation-Aware S3 Storage
================================
Organizes S3 uploads by investigation ID for easier debugging and tracing.

Usage:
    from src.core.investigation_s3 import upload_investigation_artifact, upload_investigation_logs
    
    # Auto-prefixes with investigation ID
    upload_investigation_artifact("results.json", data)
    upload_investigation_logs("debug.log", log_content)
"""

import os
import json
from pathlib import Path
from typing import Any, Optional

def _bucket() -> str:
    return os.environ.get("S3_LOG_BUCKET", "")

def _region() -> str:
    return os.environ.get("S3_LOG_REGION", "eu-west-1")

def _get_s3_client():
    if not _bucket():
        return None
    import boto3
    return boto3.client("s3", region_name=_region())

def upload_investigation_artifact(filename: str, data: Any) -> bool:
    """Upload artifact to S3 under investigation ID prefix.
    
    Args:
        filename: Name of the artifact (e.g., "rca_report.json")
        data: Content (str, bytes, or JSON-serializable)
    
    Returns:
        True if uploaded, False otherwise
    """
    if not _bucket():
        return False
    try:
        from src.core.investigation_id import get_investigation_s3_prefix
        
        s3 = _get_s3_client()
        prefix = get_investigation_s3_prefix()
        key = f"{prefix}/artifacts/{filename}"
        
        if isinstance(data, str):
            body = data.encode()
            content_type = "text/plain"
        elif isinstance(data, bytes):
            body = data
            content_type = "application/octet-stream"
        else:
            body = json.dumps(data, default=str).encode()
            content_type = "application/json"
        
        s3.put_object(Bucket=_bucket(), Key=key, Body=body, ContentType=content_type)
        from src.common.logger import get_logger
        get_logger().debug(f"[inv_s3] uploaded artifact: s3://{_bucket()}/{key}")
        return True
    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[inv_s3] artifact upload failed: {e}")
        return False

def upload_investigation_logs(filename: str, content: str) -> bool:
    """Upload log file to S3 under investigation ID prefix.
    
    Args:
        filename: Name of the log file (e.g., "query.log")
        content: Log content
    
    Returns:
        True if uploaded, False otherwise
    """
    if not _bucket():
        return False
    try:
        from src.core.investigation_id import get_investigation_s3_prefix
        
        s3 = _get_s3_client()
        prefix = get_investigation_s3_prefix()
        key = f"{prefix}/logs/{filename}"
        
        s3.put_object(
            Bucket=_bucket(),
            Key=key,
            Body=content.encode(),
            ContentType="text/plain",
        )
        from src.common.logger import get_logger
        get_logger().debug(f"[inv_s3] uploaded logs: s3://{_bucket()}/{key}")
        return True
    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[inv_s3] log upload failed: {e}")
        return False

def get_investigation_s3_url() -> str:
    """Get the S3 console URL for current investigation's artifacts and logs.
    
    Returns:
        Console URL or empty string if no investigation ID set
    """
    from src.core.investigation_id import get_investigation_id
    
    inv_id = get_investigation_id()
    if not inv_id or not _bucket():
        return ""
    
    prefix = f"rca-investigations/{inv_id}"
    region = _region()
    # AWS S3 console URL format
    return f"https://s3.console.aws.amazon.com/s3/buckets/{_bucket()}?prefix={prefix}"
