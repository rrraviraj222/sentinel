"""
Runbook Agent Package
======================
Generates structured runbooks and human handoff notes.

Public API:
    generate_runbook(root_service, confidence, signals, ...) -> dict
    build_handoff(confidence, escalation_needed, ...)        -> dict
"""
from src.agents.runbook.runbook_generator import generate_runbook
from src.agents.runbook.handoff import build_handoff

__all__ = ["generate_runbook", "build_handoff"]
