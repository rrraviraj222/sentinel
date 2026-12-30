"""
Confidence Intelligence Package
=================================
Evidence-based confidence calculation.

Public API:
    calculate(agent_findings, ranked_evidence, ...) -> dict
    level_from_score(score)                         -> str
"""
from src.intelligence.confidence.confidence_engine import calculate, level_from_score

__all__ = ["calculate", "level_from_score"]
