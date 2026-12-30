from pydantic import BaseModel, Field
from langchain_core.prompts import ChatPromptTemplate


class EscalationAssessment(BaseModel):
    """LLM-structured output for escalation detection."""
    escalate: bool = Field(description="Whether findings warrant escalation to full investigation")
    reason: str = Field(default="", description="One sentence explanation if escalate=true, empty if false")
    observed_issues: list[str] = Field(default_factory=list, description="Short description of each notable issue found, even minor ones")


ESCALATION_DETECTION_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are a severity assessor for an incident management system.
Given agent findings from a direct query, determine:
1. Whether this requires escalation to a full investigation
2. Any issues observed (even if not escalation-worthy)

Escalate if you detect ANY of:
- Pod crash loops or repeated restarts
- OOM kills or memory exhaustion
- Probe failures (liveness/readiness) causing service unavailability
- Deployment failures or rollback signals
- Sustained error rates (5xx, connection refused, timeouts)
- Cascading failures across multiple services
- Widespread degradation or outage indicators
- Sustained CPU spike (>70% of limit or >500mc absolute)
- PostgreSQL serialization or DB concurrency errors
- gRPC internal errors or timeout bursts
- Message queue faults (dead-letter, DLQ, r-fault)
- Any signal suggesting active incident rather than a simple status check

Do NOT escalate for:
- Normal metric values within expected ranges
- Informational status checks with no anomalies
- Single transient errors without pattern

IMPORTANT: Only consider signals attributed to the TARGET service mentioned in the findings.
Ignore namespace-wide noise from other services."""),
    ("human", "{findings}"),
])
