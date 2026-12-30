from enum import Enum
from pydantic import BaseModel, Field
from typing import Literal, Optional


class InvestigationMode(str, Enum):
    """Top-level routing modes for the chat graph."""
    FULL_INCIDENT  = "FULL_INCIDENT"
    K8S_ONLY       = "K8S_ONLY"
    GCP_ONLY       = "GCP_ONLY"
    CODE_ONLY      = "CODE_ONLY"
    KNOWLEDGE_ONLY = "KNOWLEDGE_ONLY"
    GENERAL_CHAT   = "GENERAL_CHAT"


class RoutedIntent(BaseModel):
    """Output of intent_router — drives chat_graph conditional edges."""
    mode: InvestigationMode = InvestigationMode.FULL_INCIDENT
    service_name: Optional[str] = None
    namespace: Optional[str] = None
    time_window: Optional[str] = None
    trace_id: Optional[str] = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reason: str = ""


class IntentClassification(BaseModel):
    intent: Literal[
        "direct_k8s", "direct_gcp", "direct_metrics", "direct_logs",
        "direct_code", "direct_knowledge", "investigate",
        "pipeline_failure",
        "summary", "recommendations", "followup", "unknown",
    ]
    domain: Literal["k8s", "gcp", "metrics", "logs", "code", "knowledge", "mixed"] = "mixed"
    target: str = ""
    service_name: Optional[str] = None
    namespace: Optional[str] = None
    environment: Optional[str] = None
    time_range: Optional[str] = None
    deployment_id: Optional[str] = None
    trace_id: Optional[str] = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reason: str = ""
    needs_clarification: bool = False
    requires_live_service: bool = Field(
        default=True,
        description="Whether this query requires a real deployed service in the infrastructure to answer. "
                    "False for guidance, how-to, architecture advice, or questions answerable from prior context alone."
    )


class FollowupDetection(BaseModel):
    followup: bool = Field(description="Whether the message is a follow-up to prior investigation")
    reason: str = Field(default="", description="One sentence explanation")


class ReflectionCritique(BaseModel):
    quality_score: int = Field(default=5, ge=1, le=10)
    reasoning_quality: int = Field(default=5, ge=1, le=10)
    evidence_coverage: int = Field(default=5, ge=1, le=10)
    recommendation_quality: int = Field(default=5, ge=1, le=10)
    weak_claims: list[str] = Field(default_factory=list)
    unsupported_conclusions: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    root_cause_is_symptom: bool = False
    suggested_root_cause: str = ""
    evidence_reranking: list[dict] = Field(default_factory=list)
    confidence_adjustment: Literal["raise", "lower", "keep"] = "keep"
    overall_verdict: Literal["sufficient", "needs_improvement", "insufficient"] = "sufficient"
