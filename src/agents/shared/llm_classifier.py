"""
LLM Query Classifier
======================
Shared LLM-based query classifier for domain sub-agents.
Uses structured output with natural language descriptions.
Falls back to simple heuristics if LLM is unavailable.
"""
from __future__ import annotations

import logging
import time
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class QueryClassification(BaseModel):
    query_type: str = Field(description="The classified query type")
    subtype: str = Field(description="More specific subtype")
    confidence: float = Field(description="Confidence 0.0-1.0")
    reason: str = Field(description="Brief reason for classification")


def classify_with_llm(
    query: str,
    domain: str,
    types_description: str,
    valid_types: list[str],
    default_type: str = "investigation",
) -> dict:
    """Classify a query using LLM reasoning.

    Args:
        query: user query string
        domain: agent domain (gcp, k8s, code, knowledge)
        types_description: natural language description of all types
        valid_types: list of valid type strings for validation
        default_type: fallback type if LLM fails

    Returns:
        {"query_type": str, "subtype": str, "confidence": float}
    """
    start = time.time()
    try:
        from src.core.llm import get_chat_llm
        from langchain_core.prompts import ChatPromptTemplate

        prompt = ChatPromptTemplate.from_messages([
            ("system", f"""You are a query classifier for a {domain} observability agent.

Given a user query, classify it into exactly one type. Here are the types:

{types_description}

Pick the most specific type that matches the user's intent. Consider what they actually want to DO, not just the words they used."""),
            ("human", "{query}"),
        ])

        llm = get_chat_llm().with_structured_output(QueryClassification)
        result: QueryClassification = (prompt | llm).invoke({"query": query})
        data = result.model_dump()

        if data["query_type"] not in valid_types:
            data["query_type"] = default_type
            data["subtype"] = "general"
            data["confidence"] = 0.5

        latency = round((time.time() - start) * 1000)
        logger.info(f"[query_classifier:{domain}] type={data['query_type']} confidence={data['confidence']:.2f} latency={latency}ms")
        return data

    except Exception as e:
        logger.warning(f"[query_classifier:{domain}] LLM failed: {e}, using default")
        return _heuristic_fallback(query, valid_types, default_type)


def _heuristic_fallback(query: str, valid_types: list[str], default_type: str) -> dict:
    """Keyword-based fallback when LLM is unavailable."""
    q = query.lower()

    # Specific rules first (order matters — more specific before generic)
    rules = [
        # K8s
        (["hpa", "autoscal", "horizontal pod"], "hpa"),
        (["events", "recent events"], "events"),
        (["logs for", "pod logs", "show logs", "get logs"], "logs"),
        # GCP
        (["cpu", "memory usage", "latency", "error rate", "metrics", "p99", "p50"], "metrics"),
        (["trace id", "trace ", "distributed trace"], "trace"),
        (["error logs", "cloud logging"], "logs"),
        # Code
        (["merge request", "recent mr", "who deployed", "recent mrs"], "mrs"),
        (["deployment history", "rollout"], "deployment"),
        (["diff", "what changed"], "diff"),
        (["search for", "find the", "grep"], "search"),
        # Knowledge (before investigation — "runbook for OOM" is runbook, not investigation)
        (["dependency", "upstream", "downstream", "who calls", "topology"], "topology"),
        (["runbook", "how to fix", "playbook"], "runbook"),
        (["blast radius", "affected", "impact if"], "blast_radius"),
        (["similar incident", "historical", "seen before"], "history"),
        # Investigation signals last among rules
        (["why ", "failing", "crash", "oom", "probe fail", "broke", "unhealthy"], "investigation"),
    ]

    for keywords, qtype in rules:
        if qtype not in valid_types:
            continue
        if any(kw in q for kw in keywords):
            return {"query_type": qtype, "subtype": "general", "confidence": 0.70}

    # Inventory detection last — uses "pods"/"deployments"/"services"/"nodes" words
    if "inventory" in valid_types:
        resource_words = {"pods": "pods", "pod": "pods", "deployments": "deployments",
                          "deployment": "deployments", "services": "services",
                          "service": "services", "nodes": "nodes", "node": "nodes"}
        action_words = ("show", "list", "get", "describe")
        has_action = any(a in q for a in action_words)
        found_resource = next((v for k, v in resource_words.items() if k in q), None)
        if has_action and found_resource:
            return {"query_type": "inventory", "subtype": found_resource, "confidence": 0.75}
        if found_resource and " in " in q:
            return {"query_type": "inventory", "subtype": found_resource, "confidence": 0.70}

    return {"query_type": default_type, "subtype": "general", "confidence": 0.50}
