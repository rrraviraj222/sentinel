"""
Legacy: recommendation_chat_node
==================================
Kept for backward compat with chat_graph wiring.
Returns ranked recommendations from state as plain text.

Not part of the production intelligence pipeline.
Production path: rank_recommendations_node → final_rca_node
"""
from src.graph.nodes.recommendation_chat import recommendation_chat_node  # noqa: F401

__all__ = ["recommendation_chat_node"]
