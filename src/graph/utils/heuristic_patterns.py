"""
Heuristic Signal Detection
===========================
Detects dependency hints, blast-radius risks, and known risk patterns
from evidence text using LLM. No hardcoded keyword lists.
"""
from __future__ import annotations

from src.common.logger import get_logger

logger = get_logger()


def detect_heuristic_signals(text_blob: str) -> dict:
    """
    Use LLM to detect dependency hints, blast-radius risks, and known risk patterns
    from a lowercased evidence text blob.

    Returns dict with dependency_hints, blast_radius_hints, known_risk_patterns.
    """
    if not text_blob or not text_blob.strip():
        return {"dependency_hints": [], "blast_radius_hints": [], "known_risk_patterns": []}

    try:
        from langchain_core.prompts import ChatPromptTemplate
        from pydantic import BaseModel
        from src.core.llm import get_chat_llm

        class HeuristicResult(BaseModel):
            dependency_hints:    list[str]
            blast_radius_hints:  list[str]
            known_risk_patterns: list[str]

        prompt = ChatPromptTemplate.from_messages([
            ("system", """Analyze this incident evidence text and extract three types of signals:

1. dependency_hints: signals that a service depends on or calls another service
   (e.g. gRPC calls, HTTP upstream, database queries, cache access, queue consumption)

2. blast_radius_hints: signals that indicate the failure may spread or already has spread
   (e.g. timeout cascades, connection refused propagating, OOM causing restarts,
   readiness/liveness failures, HPA scaling failures, node pressure)

3. known_risk_patterns: specific risk patterns detected
   (e.g. "gRPC timeout may indicate downstream dependency degradation",
   "OOM + restart pattern suggests memory pressure",
   "consumer disconnect may cause message backlog")

Return only what is clearly evidenced in the text. Empty lists if nothing detected.
Keep each item to one concise sentence."""),
            ("human", "{text}"),
        ])

        llm = get_chat_llm().with_structured_output(HeuristicResult)
        result: HeuristicResult = (prompt | llm).invoke({"text": text_blob[:3000]})
        return {
            "dependency_hints":    result.dependency_hints,
            "blast_radius_hints":  result.blast_radius_hints,
            "known_risk_patterns": result.known_risk_patterns,
        }

    except Exception as e:
        logger.debug(f"[heuristic_patterns] LLM failed: {e}")
        return {"dependency_hints": [], "blast_radius_hints": [], "known_risk_patterns": []}
