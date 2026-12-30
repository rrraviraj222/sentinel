"""
Standard Agent Finding Schema
================================
Single contract for all agent outputs: k8s, gcp, code, knowledge.

Rules:
- No raw pod dumps, no raw logs, no full diffs, no huge docs.
- Only compressed, structured evidence items.
- Every agent returns AgentFinding — graph logic never guesses field names.
"""
from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class EvidenceItem(BaseModel):
    """One compressed, structured signal from any source."""
    timestamp: Optional[str] = None
    source: Literal["k8s", "gcp", "code", "knowledge"]
    service: Optional[str] = None
    namespace: Optional[str] = None
    severity: Literal["info", "warning", "error", "critical"] = "info"
    signal_type: Literal[
        "restart", "oom", "latency", "error_log",
        "deployment", "trace", "dependency", "config", "unknown",
    ] = "unknown"
    summary: str
    raw_ref: Optional[str] = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class AgentFinding(BaseModel):
    """Standard output contract for every agent."""
    agent: Literal["k8s", "gcp", "code", "knowledge"]
    issue: str = ""
    evidence: list[EvidenceItem] = Field(default_factory=list)
    metrics: dict = Field(default_factory=dict)
    timeline: list[dict] = Field(default_factory=list)
    suspected_root_cause: Optional[str] = None
    confidence: Literal["low", "medium", "high"] = "low"
    called_service: Optional[str] = None
    limitations: list[str] = Field(default_factory=list)
