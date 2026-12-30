from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class EvidenceType(str, Enum):
    ROOT_CAUSE = "root_cause"
    CONTRIBUTING_FACTOR = "contributing_factor"
    SYMPTOM = "symptom"
    OBSERVABILITY_GAP = "observability_gap"
    NOISE = "noise"


class Evidence(BaseModel):
    id: str

    source: str
    service: str

    signal: str
    description: str

    severity: str = "low"

    confidence: float = 0.5
    relevance: float = 0.5

    evidence_type: EvidenceType = EvidenceType.SYMPTOM

    timestamp: Optional[str] = None

    namespace: Optional[str] = None
    pod: Optional[str] = None

    raw_ref: Optional[str] = None

    tags: list[str] = Field(default_factory=list)

    timeline_group: Optional[str] = None

    suspected_root_cause: Optional[str] = None
