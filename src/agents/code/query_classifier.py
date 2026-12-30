"""
Code Query Classifier
======================
LLM-based classification for Code/GitLab queries.
"""
from __future__ import annotations

_TYPES_DESCRIPTION = """
- architecture: User wants to understand how the code is structured, the module layout, how data flows through the system, or wants an overview/explanation of the codebase.
- investigation: User wants to know why something broke, what risky change was deployed, what caused a regression, or wants to investigate a code-related incident.
- diff: User wants to see what code changed — an MR diff, a comparison between versions, or the actual lines that were modified.
- mrs: User wants to list merge requests — recent MRs, open MRs, who merged/deployed what, or MR history for a service.
- deployment: User wants deployment history — when was it deployed, what release is running, rollout status, helm/CI pipeline info.
- search: User wants to find something specific in the code — a function, class, file, config value, or grep for a pattern.
"""

_VALID_TYPES = ["architecture", "investigation", "diff", "mrs", "deployment", "search"]


def classify(query: str) -> dict:
    from src.agents.shared.llm_classifier import classify_with_llm
    return classify_with_llm(
        query=query,
        domain="code",
        types_description=_TYPES_DESCRIPTION,
        valid_types=_VALID_TYPES,
        default_type="investigation",
    )
