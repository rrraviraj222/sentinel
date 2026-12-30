"""
K8s Query Classifier
=====================
LLM-based classification for Kubernetes queries.
"""
from __future__ import annotations

_TYPES_DESCRIPTION = """
- logs: User wants to see pod or container logs — current logs, previous crash logs, or logs from a specific container.
- events: User wants to see Kubernetes events — recent events in a namespace, warning events, or event history.
- hpa: User wants HPA (Horizontal Pod Autoscaler) information — current scaling status, min/max replicas, or scaling metrics.
- inventory: User wants to list Kubernetes resources — pods, deployments, services, nodes, or general resource status.
- investigation: User wants to investigate why a pod/service is unhealthy — crashloops, OOMKilled, probe failures, restarts, pending pods, or general debugging.
"""

_VALID_TYPES = ["logs", "events", "hpa", "inventory", "investigation"]


def classify(query: str) -> dict:
    from src.agents.shared.llm_classifier import classify_with_llm
    return classify_with_llm(
        query=query,
        domain="k8s",
        types_description=_TYPES_DESCRIPTION,
        valid_types=_VALID_TYPES,
        default_type="investigation",
    )
