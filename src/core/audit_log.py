"""
Audit Logger
==============
Logs every investigation action and tool call with user identity for traceability.
Appends to artifacts/audit/audit.jsonl and artifacts/audit/tool_calls.jsonl
"""

import json
from datetime import datetime, timezone
from pathlib import Path

_AUDIT_DIR = Path(__file__).resolve().parent.parent.parent / "artifacts" / "audit"


def log_investigation(
    user_id: str,
    email: str,
    service: str,
    namespace: str,
    time_window: str,
    thread_id: str,
    action: str = "investigation",
    extra: dict | None = None,
):
    _AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    entry = {
        "user_id": user_id,
        "email": email,
        "service": service,
        "namespace": namespace,
        "time_window": time_window,
        "thread_id": thread_id,
        "action": action,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if extra:
        entry.update(extra)

    with open(_AUDIT_DIR / "audit.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, default=str) + "\n")
    try:
        from src.core.log_shipper import rotate_and_ship
        rotate_and_ship(_AUDIT_DIR / "audit.jsonl")
    except Exception:
        pass


def log_tool_call(
    tool_name: str,
    agent: str = "",
    service: str = "",
    namespace: str = "",
    time_window: str = "",
    allowed: bool = True,
    reason: str = "",
) -> None:
    """
    Log every tool call decision (allowed or blocked) to tool_calls.jsonl.

    Fields logged (from TODO spec):
    - tool_name, agent, service, namespace, time_window
    - allowed (True/False), reason
    - timestamp
    """
    try:
        _AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        entry = {
            "timestamp":  datetime.now(timezone.utc).isoformat(),
            "tool_name":  tool_name,
            "agent":      agent,
            "service":    service,
            "namespace":  namespace,
            "time_window": time_window,
            "allowed":    allowed,
            "reason":     reason,
        }
        with open(_AUDIT_DIR / "tool_calls.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
        from src.core.log_shipper import rotate_and_ship
        rotate_and_ship(_AUDIT_DIR / "tool_calls.jsonl")
    except Exception:
        pass  # audit must never crash the agent
