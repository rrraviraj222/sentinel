"""
Legacy: rca_summary_node
=========================
Kept for backward compat with chat_graph wiring.
Returns a plain-text RCA summary from state.

Not part of the production intelligence pipeline.
Production path: draft_rca_node → rca_quality_grader_node → final_rca_node
"""
from src.graph.nodes.rca_summary import rca_summary_node  # noqa: F401

__all__ = ["rca_summary_node"]
