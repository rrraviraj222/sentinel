"""
Investigation ID Management
=============================
Generates and tracks unique investigation IDs for each query.
Automatically included in all logs, S3 storage, local files, and UI.

Usage:
    from src.core.investigation_id import set_investigation_id, get_investigation_id, gen_investigation_id
    
    inv_id = gen_investigation_id()  # Generate UUID
    set_investigation_id(inv_id)     # Set globally (ContextVar, cross-thread safe)
    
    # All subsequent logs/S3/local storage automatically includes investigation_id
    logger.info("Query started")  # logs include investigation_id
    
    # S3 storage organized as: s3://bucket/rca-investigations/{investigation_id}/...
    # Local storage: artifacts/investigations/{investigation_id}/...
"""

import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_investigation_id: ContextVar[str] = ContextVar("investigation_id", default="")

def gen_investigation_id() -> str:
    """Generate a new unique investigation ID (short UUID)."""
    return str(uuid.uuid4())[:8]  # Short 8-char ID for readability

def set_investigation_id(inv_id: str) -> None:
    """Set the current investigation ID (thread/async-safe via ContextVar)."""
    _investigation_id.set(inv_id)

def get_investigation_id() -> str:
    """Get the current investigation ID. Returns empty string if not set."""
    return _investigation_id.get("")

def clear_investigation_id() -> None:
    """Clear the current investigation ID."""
    _investigation_id.set("")

def get_investigation_dir(base: str = "artifacts") -> Path:
    """Get investigation-specific directory. Creates if needed.
    
    Args:
        base: Base directory (default: "artifacts")
    
    Returns:
        Path like artifacts/investigations/{inv_id}/ or just artifacts/ if no inv_id set.
    """
    inv_id = get_investigation_id()
    if not inv_id:
        return Path(base)
    dir_path = Path(base) / "investigations" / inv_id
    dir_path.mkdir(parents=True, exist_ok=True)
    return dir_path

def get_investigation_s3_prefix() -> str:
    """Get S3 prefix for investigation-specific storage.
    
    Returns:
        "rca-investigations/{inv_id}" or "rca-investigations/ungrouped" if no inv_id.
    """
    inv_id = get_investigation_id()
    if not inv_id:
        return "rca-investigations/ungrouped"
    return f"rca-investigations/{inv_id}"

def investigation_metadata() -> dict:
    """Get investigation metadata for logging/storage.
    
    Returns:
        Dict with investigation_id, timestamp, etc.
    """
    return {
        "investigation_id": get_investigation_id(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "dir": str(get_investigation_dir()),
        "s3_prefix": get_investigation_s3_prefix(),
    }
