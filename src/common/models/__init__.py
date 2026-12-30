"""
Typed Pydantic Models
======================
Shared models used across the RCA platform.
"""

from pydantic import BaseModel, Field
from typing import Literal
from datetime import datetime


class EvidenceItem(BaseModel):
    """A single piece of investigation evidence."""
    source: Literal["gcp", "k8s", "code", "knowledge", "trace", "metrics"]
    service: str = "unknown"
    signal: str = ""
    description: str = ""
    confidence: Literal["high", "medium", "low"] = "low"
    evidence_type: Literal["root_cause", "symptom", "observability_gap", "contributing_factor"] = "contributing_factor"
    timestamp: str | None = None
    raw: dict = Field(default_factory=dict)


class TimelineEvent(BaseModel):
    """A single event in the incident timeline."""
    timestamp: str
    event: str
    source: str = ""
    severity: Literal["critical", "high", "medium", "low", "info"] = "info"
    service: str = ""
    confidence: float = 0.5
    causal_link: str | None = None


class DependencyEdge(BaseModel):
    """A dependency relationship between services."""
    source: str
    target: str
    confidence: float = 0.5
    call_count: int = 0
    avg_latency_ms: float = 0.0
    has_errors: bool = False
    edge_type: Literal["runtime", "static", "inferred"] = "inferred"


class BlastRadiusResult(BaseModel):
    """Result of blast radius calculation."""
    source_service: str
    severity: Literal["critical", "high", "medium", "low"] = "low"
    total_impact_score: float = 0.0
    impacted_service_count: int = 0
    impacted_services: dict = Field(default_factory=dict)


class RemediationStep(BaseModel):
    """A single remediation action."""
    action: str
    service: str
    namespace: str = ""
    reason: str = ""
    risk: Literal["high", "medium", "low"] = "medium"
    params: dict = Field(default_factory=dict)


class InvestigationContext(BaseModel):
    """Context propagated through the investigation."""
    correlation_id: str = ""
    service: str = "unknown"
    namespace: str = "unknown"
    time_range: str = "30m"
    incident_time: str = ""
    symptoms: list[str] = Field(default_factory=list)
    trace_ids: list[str] = Field(default_factory=list)
    round_number: int = 1
    max_rounds: int = 3
