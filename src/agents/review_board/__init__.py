"""
Review Board Agent Package
===========================
Multi-agent consensus and evidence validation.

Public API:
    run_review_board(agent_findings, ranked_evidence, ...) -> dict
"""
from src.agents.review_board.consensus import run_review_board

__all__ = ["run_review_board"]
