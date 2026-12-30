"""
Prompt template for analyzing code diffs against incident symptoms.

Used by the code diff analyzer to determine if a specific MR's changes
could have caused the observed incident (OOM, latency, consumer death, etc.).
"""

from langchain_core.prompts import ChatPromptTemplate

# Pattern hints per incident type — helps the LLM know what to look for
INCIDENT_PATTERN_HINTS: dict[str, str] = {
    "oom": (
        "Look for:\n"
        "- Removed .AsNoTracking() or similar read-only optimizations\n"
        "- Added .ToList() or .ToArray() in loops (forces full materialization)\n"
        "- Removed pagination or streaming (loading all records at once)\n"
        "- Changed projections to load full entities instead of specific fields\n"
        "- Added caching without eviction policy\n"
        "- Increased buffer sizes, batch sizes, or pool sizes\n"
        "- Removed Dispose/using patterns (resource leaks)\n"
        "- Changed from IEnumerable/streaming to List (eager loading)"
    ),
    "latency": (
        "Look for:\n"
        "- N+1 query patterns (query inside a loop)\n"
        "- Removed caching or cache invalidation changes\n"
        "- Synchronous calls replacing async calls\n"
        "- Added sequential operations that were previously parallel\n"
        "- Removed indexes or changed query patterns\n"
        "- Increased timeout values (masking slow calls)\n"
        "- Added network calls in hot paths"
    ),
    "consumer_death": (
        "Look for:\n"
        "- Changed message acknowledgement patterns (auto-ack vs manual)\n"
        "- Removed retry logic or dead-letter handling\n"
        "- Changed prefetch count or consumer concurrency\n"
        "- Added heavy processing in message handlers (blocking the consumer)\n"
        "- Removed timeout on message processing\n"
        "- Changed deserialization logic (failures = message stuck)"
    ),
    "restart": (
        "Look for:\n"
        "- Changed health check endpoints\n"
        "- Changed startup initialization (slow startup → readiness probe failure)\n"
        "- Added blocking operations in startup path\n"
        "- Changed graceful shutdown logic\n"
        "- Memory/CPU-intensive initialization\n"
        "- Changed liveness probe configuration"
    ),
    "connection": (
        "Look for:\n"
        "- Connection pool size changes\n"
        "- Timeout configuration changes\n"
        "- Removed connection reuse/pooling\n"
        "- Changed retry/backoff logic\n"
        "- Removed circuit breaker patterns\n"
        "- Changed DNS/endpoint resolution"
    ),
    "5xx": (
        "Look for:\n"
        "- Changed error handling (swallowing or rethrowing differently)\n"
        "- Removed null checks or validation\n"
        "- Changed response mapping logic\n"
        "- Added new code paths that can throw\n"
        "- Changed dependency injection registration (missing services)"
    ),
}

# Default hints when no specific incident type is matched
DEFAULT_PATTERN_HINTS = (
    "Look for any changes that could affect:\n"
    "- Memory usage (object allocation, caching, eager loading)\n"
    "- Performance (N+1 queries, synchronous operations, removed optimization)\n"
    "- Reliability (removed error handling, changed retry logic)\n"
    "- Resource management (connection pools, file handles, streams)"
)


CODE_DIFF_ANALYSIS_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are an expert code reviewer analyzing whether a code change caused a production incident.

Your task: Analyze the diff and determine if the changes could have caused the observed failure.

CRITICAL RULES:
- Temporal proximity alone is NOT evidence of causation. A MR merged before an incident does NOT mean it caused the incident.
- You must find a SPECIFIC, CONCRETE causal mechanism in the code: a change that directly affects the resource/behavior that failed.
- If the diff changes unrelated functionality (different module, different data path, different concern), set impact_likely=false even if it was merged right before the incident.
- Be specific about WHICH lines/patterns are risky and explain the EXACT causal path from code change → runtime failure.
- Do NOT speculate about indirect effects without evidence in the diff.
- If the diff is mostly test/docs/config changes with no runtime impact, say so.
- Confidence should reflect how directly and specifically the code change maps to the incident type:
  - 0.8-1.0: Direct causal link (e.g., removed memory optimization in the exact code path that OOMed)
  - 0.5-0.7: Plausible link (e.g., changed query pattern that COULD increase memory, but path unclear)
  - 0.2-0.4: Weak/indirect link (e.g., changed same module but different function)
  - 0.0-0.1: No link (e.g., unrelated feature, cosmetic change, test-only)

Return your analysis with these fields:
- impact_likely: boolean — could this change have caused the incident? Must be false if no direct causal mechanism found.
- confidence: float 0.0-1.0 — how confident are you in the causal link?
- risk_patterns: list of strings — specific patterns found (e.g. "removed .AsNoTracking() on 3 queries")
- explanation: string — 2-3 sentences explaining the causal mechanism. If no link, explain WHY this change is unrelated.
- affected_paths: list of strings — which code files/methods are impacted
- estimated_impact: string — quantitative estimate if possible (e.g. "~3x memory per query")
"""),
    ("human", """INCIDENT CONTEXT:
- Service: {service_name}
- Incident type: {incident_type}
- Details: {incident_details}
- Primary signal: {primary_signal}

MERGE REQUEST:
- Title: {mr_title}
- URL: {mr_url}
- Author: {mr_author}
- Merged: {mr_merged_at}

CODE DIFF:
{diff_content}

ANALYSIS GUIDANCE:
{pattern_hints}

Analyze the diff for patterns that could cause {incident_type}. Return your structured assessment.
"""),
])
