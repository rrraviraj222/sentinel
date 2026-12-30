"""
Legacy: logs_chat_node
=======================
Kept for backward compat with chat_graph wiring.
Fetches raw logs from K8s/GCP and returns them as markdown.

Not part of the production intelligence pipeline.
Production path: direct_agent_graph → k8s_node → format_direct_answer
"""
from src.graph.nodes.logs_chat import logs_chat_node  # noqa: F401

__all__ = ["logs_chat_node"]
