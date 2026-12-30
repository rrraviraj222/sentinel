"""
Failure Pattern Matching
=========================
Classifies a set of evidence signals into known failure patterns using LLM.
No hardcoded keyword lists or required/supporting signal tuples.
"""
from __future__ import annotations

from dataclasses import dataclass
from src.common.logger import get_logger

logger = get_logger()


@dataclass
class PatternMatch:
    pattern_name:    str
    display_name:    str
    confidence:      float
    matched_signals: list[str]
    description:     str
    remediation:     str


def match_failure_patterns(
    evidence: list[dict],
    min_confidence: float = 0.50,
) -> list[PatternMatch]:
    """
    Use LLM to classify evidence into failure patterns.
    Returns list of PatternMatch sorted by confidence desc.
    """
    if not evidence:
        return []

    try:
        from langchain_core.prompts import ChatPromptTemplate
        from pydantic import BaseModel, Field
        from src.core.llm import get_chat_llm

        class Pattern(BaseModel):
            pattern_name:    str = Field(description="snake_case pattern identifier")
            display_name:    str = Field(description="human-readable name")
            confidence:      float = Field(ge=0.0, le=1.0)
            matched_signals: list[str]
            description:     str
            remediation:     str

        class PatternResult(BaseModel):
            patterns: list[Pattern]

        # Compact evidence summary for LLM
        signals = list({
            (ev.get("signal_type") or ev.get("signal") or "unknown")
            for ev in evidence
        })
        summaries = [
            (ev.get("summary") or ev.get("description") or "")[:200]
            for ev in evidence[:20]
        ]

        prompt = ChatPromptTemplate.from_messages([
            ("system", """You are an SRE failure pattern classifier.
Given a list of observed signals and evidence summaries from an incident investigation,
identify which failure patterns are present.

Common patterns to consider (but not limited to):
- oom_memory_leak: Pod OOMKilled, memory growth, exit code 137
- deployment_rollback: Error spike correlated with a recent deployment or config change
- consumer_disconnect: Message consumer lost connection to broker (RabbitMQ/Kafka), message backlog
- cascade_failure: Failure propagating through service dependency chain (503s, upstream errors)
- config_drift: Misconfiguration causing errors without pod restarts
- db_connection_pool: Database connection pool exhausted, too many connections
- cert_expiry: TLS/x509 certificate expired or invalid
- resource_starvation: CPU throttling or node resource pressure causing latency

Only return patterns with genuine evidence. Do not force matches.
confidence: 0.9+ = strong evidence, 0.7-0.9 = moderate, 0.5-0.7 = weak but plausible, <0.5 = skip."""),
            ("human", "Signals observed: {signals}\n\nEvidence summaries:\n{summaries}"),
        ])

        llm = get_chat_llm().with_structured_output(PatternResult)
        result: PatternResult = (prompt | llm).invoke({
            "signals": ", ".join(signals),
            "summaries": "\n".join(f"- {s}" for s in summaries if s),
        })

        matches = [
            PatternMatch(
                pattern_name=p.pattern_name,
                display_name=p.display_name,
                confidence=round(p.confidence, 3),
                matched_signals=p.matched_signals,
                description=p.description,
                remediation=p.remediation,
            )
            for p in result.patterns
            if p.confidence >= min_confidence
        ]
        matches.sort(key=lambda m: m.confidence, reverse=True)
        return matches

    except Exception as e:
        logger.warning(f"[failure_patterns] LLM classification failed: {e}")
        return []


def all_pattern_names() -> list[str]:
    """Return common pattern names for reference."""
    return [
        "oom_memory_leak", "deployment_rollback", "consumer_disconnect",
        "cascade_failure", "config_drift", "db_connection_pool",
        "cert_expiry", "resource_starvation",
    ]
