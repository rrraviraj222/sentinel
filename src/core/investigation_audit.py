"""
Investigation Audit Logging
==============================
Tracks investigation lifecycle with automatic investigation ID inclusion.

Usage:
    from src.core.investigation_audit import log_investigation_start, log_investigation_complete, log_investigation_error
    
    inv_id = log_investigation_start(user_id, query)
    # ... investigation runs ...
    log_investigation_complete(inv_id, duration_s, result_type)
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

def _audit_dir() -> Path:
    """Get audit logs directory."""
    path = Path("artifacts/audit")
    path.mkdir(parents=True, exist_ok=True)
    return path

def _write_audit(event_type: str, data: dict) -> bool:
    """Write audit log entry (JSONL format)."""
    try:
        from src.core.investigation_id import get_investigation_id
        
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "investigation_id": get_investigation_id(),
            **data,
        }
        
        audit_file = _audit_dir() / "investigations.jsonl"
        with open(audit_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
        return True
    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[audit] write failed: {e}")
        return False

def log_investigation_start(user_id: str, query: str, namespace: str = "", service: str = "") -> str:
    """Log investigation start event.
    
    Args:
        user_id: User ID
        query: User query/question
        namespace: Kubernetes namespace (optional)
        service: Service name (optional)
    
    Returns:
        Investigation ID
    """
    from src.core.investigation_id import get_investigation_id
    
    _write_audit("investigation_start", {
        "user_id": user_id,
        "query": query[:200],
        "namespace": namespace,
        "service": service,
    })
    
    return get_investigation_id()

def log_investigation_complete(inv_id: str, duration_s: float, result_type: str, 
                               service: str = "", namespace: str = ""):
    """Log investigation completion.
    
    Args:
        inv_id: Investigation ID
        duration_s: Duration in seconds
        result_type: Type of result (direct/rca/error)
        service: Service name (optional)
        namespace: Kubernetes namespace (optional)
    """
    _write_audit("investigation_complete", {
        "duration_s": duration_s,
        "result_type": result_type,
        "service": service,
        "namespace": namespace,
        "investigation_id": inv_id,
    })

def log_investigation_error(inv_id: str, error_msg: str, error_type: str = "unknown"):
    """Log investigation error.
    
    Args:
        inv_id: Investigation ID
        error_msg: Error message
        error_type: Error category (validation/timeout/api_error/etc)
    """
    _write_audit("investigation_error", {
        "error_msg": error_msg[:200],
        "error_type": error_type,
        "investigation_id": inv_id,
    })

def log_investigation_tool_call(inv_id: str, tool_name: str, service: str = "", 
                               domain: str = ""):
    """Log tool invocation during investigation.
    
    Args:
        inv_id: Investigation ID
        tool_name: Name of tool (kubernetes, gcp, gitlab, knowledge, etc)
        service: Service name (optional)
        domain: Domain/category (k8s, gcp, code, knowledge)
    """
    _write_audit("tool_call", {
        "tool_name": tool_name,
        "domain": domain,
        "service": service,
        "investigation_id": inv_id,
    })

def get_investigation_audit_trail(inv_id: str) -> list[dict]:
    """Retrieve all audit log entries for an investigation.
    
    Args:
        inv_id: Investigation ID to search for
    
    Returns:
        List of audit entries
    """
    entries = []
    audit_file = _audit_dir() / "investigations.jsonl"
    if not audit_file.exists():
        return entries
    
    try:
        with open(audit_file, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                entry = json.loads(line)
                if entry.get("investigation_id") == inv_id:
                    entries.append(entry)
    except Exception as e:
        from src.common.logger import get_logger
        get_logger().warning(f"[audit] read failed: {e}")
    
    return entries
