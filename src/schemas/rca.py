from pydantic import BaseModel, Field
from typing import Literal, Optional


class Recommendation(BaseModel):
    priority: str = Field(description="high, medium, or low")
    category: str = Field(
        description="infra, observability, scaling, deployment, networking, code"
    )
    action: str = Field(description="Specific actionable recommendation")
    follow_up_actions: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(
        default_factory=list,
        description="References to supporting evidence IDs",
    )


class RCAReport(BaseModel):
    summary: str = Field(description="Max 80 words. Final operational conclusion only.")
    probable_root_cause: str = Field(description="Concise root cause statement, max 80 words")
    confidence: float = Field(description="0.0 to 1.0")
    customer_impact: str = Field(description="Description of customer-facing impact")
    impacted_services: list[str] = Field(default_factory=list)
    recommendations: list[Recommendation] = Field(
        default_factory=list,
        description="Max 5 recommendations, each must reference evidence_ids",
    )
    evidence_summary: list[str] = Field(
        default_factory=list,
        description="Max 5 one-sentence evidence summaries",
    )
    timeline_summary: list[str] = Field(
        default_factory=list,
        description="Chronological event summaries",
    )


class FinalRCA(BaseModel):
    """Standard final RCA output contract (TODO spec)."""
    title: str = Field(default="", description="Short incident title, e.g. 'catalog-api OOMKilled causing schedulering-service 503s'")
    reported_service: str = Field(default="", description="Service the user reported as failing")
    root_service: str = Field(default="", description="Service where the failure actually originated")
    what_happened: str = Field(default="", description="Plain-language description of the incident")
    why_it_happened: str = Field(default="", description="Root cause explanation with evidence references")
    evidence: list[dict] = Field(default_factory=list, description="Key evidence items (max 10)")
    timeline: list[dict] = Field(default_factory=list, description="Chronological events")
    causal_chain: list[dict] = Field(default_factory=list, description="Dependency pivot chain")
    confidence: Literal["low", "medium", "high"] = Field(default="low")
    short_term_fix: str = Field(default="", description="Immediate action to restore service")
    long_term_fix: str = Field(default="", description="Permanent fix to prevent recurrence")
    limitations: list[str] = Field(default_factory=list, description="Evidence gaps or missing data")
    next_debug_steps: list[str] = Field(default_factory=list, description="Steps if root cause is still unclear")
    # Step 24: Runbook + Human Handoff
    immediate_actions: list[str] = Field(default_factory=list, description="Ordered steps to take right now (read-only)")
    verification_steps: list[str] = Field(default_factory=list, description="How to confirm the fix worked")
    rollback_steps: list[str] = Field(default_factory=list, description="How to undo if fix makes things worse")
    handoff_note: dict = Field(default_factory=dict, description="Human handoff note for on-call engineer")
    # Step 30: AI-assisted remediation
    remediation: dict = Field(default_factory=dict, description="Structured remediation recommendations")
