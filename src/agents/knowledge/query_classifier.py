"""
Knowledge Query Classifier
===========================
LLM-based classification for Knowledge/topology queries.
"""
from __future__ import annotations

_TYPES_DESCRIPTION = """
- blast_radius: User wants to know the impact if a service fails — what other services are affected, downstream impact, cascading failure scope.
- runbook: User wants operational guidance — runbook, playbook, how to fix, known remediation steps for an issue.
- history: User wants to know if this happened before — similar past incidents, historical failure patterns, previous occurrences.
- topology: User wants to understand service dependencies — who calls what, upstream/downstream services, dependency map, service architecture.
- investigation: User wants a general investigation into why something is failing or has an issue, without a more specific intent.
"""

_VALID_TYPES = ["blast_radius", "runbook", "history", "topology", "investigation"]


def classify(query: str) -> dict:
    from src.agents.shared.llm_classifier import classify_with_llm
    return classify_with_llm(
        query=query,
        domain="knowledge",
        types_description=_TYPES_DESCRIPTION,
        valid_types=_VALID_TYPES,
        default_type="topology",
    )
