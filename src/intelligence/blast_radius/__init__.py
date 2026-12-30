"""
Blast Radius Intelligence Package
===================================
Determines how many services, flows, and users are affected.

Public API:
    detect(root_service, dependency_graph, ...) -> dict
"""
from src.intelligence.blast_radius.detector import detect

__all__ = ["detect"]
