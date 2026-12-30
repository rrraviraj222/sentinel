"""
Standardized Agent Output Contract
=====================================
Every agent (k8s, gcp, code, knowledge) must produce an AgentOutput.
No raw logs go to the orchestrator — only structured evidence items.

Contract (from TODO #5):
{
    "agent": "k8s|gcp|code|knowledge",
    "issue": "",
    "evidence": [],
    "metrics": {},
    "timeline": [],
    "suspected_root_cause": "",
    "confidence": "low|medium|high",
    "called_service": null
}
"""
from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class EvidenceItem(BaseModel):
    """Standardized evidence item (TODO #6)."""
    timestamp: str = ""
    source: Literal["k8s", "gcp", "code", "knowledge"] = "k8s"
    service: str = ""
    severity: Literal["info", "warning", "error", "critical"] = "info"
    signal_type: Literal[
        "restart", "oom", "latency", "error_log",
        "deployment", "trace", "dependency", "unknown",
    ] = "unknown"
    summary: str = ""
    raw_ref: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class AgentOutput(BaseModel):
    """Standardized output contract for all agents."""
    agent: Literal["k8s", "gcp", "code", "knowledge"]
    issue: str = ""
    evidence: list[EvidenceItem] = Field(default_factory=list)
    metrics: dict = Field(default_factory=dict)
    timeline: list[dict] = Field(default_factory=list)
    suspected_root_cause: str = ""
    confidence: Literal["low", "medium", "high"] = "low"
    called_service: Optional[str] = None


# ── Converters from native agent schemas ─────────────────────────────────────

def from_k8s_finding(finding: dict) -> AgentOutput:
    """Convert K8sFinding dict → AgentOutput."""
    evidence = []
    for ev in finding.get("evidence", []):
        signal = _classify_k8s_signal(ev.get("signal", ""), ev.get("source", ""))
        evidence.append(EvidenceItem(
            source="k8s",
            service=ev.get("service", ""),
            severity=ev.get("severity", "info"),
            signal_type=signal,
            summary=ev.get("description", ""),
            timestamp=ev.get("timestamp") or "",
            confidence=_conf_str_to_float(finding.get("confidence", "low")),
        ))
    return AgentOutput(
        agent="k8s",
        issue=finding.get("issue", ""),
        evidence=evidence,
        metrics={"restart_count": finding.get("restart", 0)},
        suspected_root_cause=finding.get("suspected_root_cause") or "",
        confidence=finding.get("confidence", "low"),
    )


def from_gcp_finding(finding: dict) -> AgentOutput:
    """Convert GCPFinding dict → AgentOutput."""
    evidence = []
    for ev in finding.get("evidence", []):
        signal = _classify_gcp_signal(ev.get("signal", ""), ev.get("source", ""))
        evidence.append(EvidenceItem(
            source="gcp",
            service=ev.get("service", ""),
            severity="error",
            signal_type=signal,
            summary=ev.get("description", ""),
            timestamp=ev.get("timestamp") or "",
            confidence=_conf_str_to_float(finding.get("confidence", "low")),
        ))
    return AgentOutput(
        agent="gcp",
        issue=finding.get("issue", ""),
        evidence=evidence,
        metrics=finding.get("metrics", {}),
        timeline=finding.get("timeline", []),
        suspected_root_cause=finding.get("suspected_root_cause") or "",
        confidence=finding.get("confidence", "low"),
    )


def from_code_finding(finding: dict) -> AgentOutput:
    """Convert CodeFinding dict → AgentOutput."""
    evidence = []
    for ev in finding.get("evidence", []):
        evidence.append(EvidenceItem(
            source="code",
            service=ev.get("service", ""),
            severity="warning",
            signal_type="deployment",
            summary=ev.get("description", ""),
            timestamp=ev.get("timestamp") or "",
            confidence=_conf_str_to_float(finding.get("confidence", "low")),
        ))
    return AgentOutput(
        agent="code",
        issue=finding.get("issue", ""),
        evidence=evidence,
        metrics=finding.get("recent_change", {}),
        suspected_root_cause=finding.get("suspected_root_cause") or "",
        confidence=finding.get("confidence", "low"),
    )


def from_knowledge_finding(finding: dict) -> AgentOutput:
    """Convert KnowledgeFinding dict → AgentOutput."""
    evidence = []
    for ev in finding.get("evidence", []):
        evidence.append(EvidenceItem(
            source="knowledge",
            service=ev.get("service", ""),
            severity="info",
            signal_type="dependency",
            summary=ev.get("description", ""),
            confidence=_conf_str_to_float(finding.get("confidence", "low")),
        ))
    return AgentOutput(
        agent="knowledge",
        issue=finding.get("issue", ""),
        evidence=evidence,
        metrics=finding.get("blast_radius", {}),
        suspected_root_cause=finding.get("suspected_root_cause") or "",
        confidence=finding.get("confidence", "low"),
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _conf_str_to_float(conf: str) -> float:
    return {"high": 0.85, "medium": 0.55, "low": 0.25}.get(conf, 0.25)


def _classify_k8s_signal(signal: str, source: str) -> str:
    s = signal.lower()
    if "oom" in s or "out of memory" in s:
        return "oom"
    if "restart" in s:
        return "restart"
    if "latency" in s:
        return "latency"
    return "error_log"


def _classify_gcp_signal(signal: str, source: str) -> str:
    s = signal.lower()
    if "latency" in s:
        return "latency"
    if "trace" in source:
        return "trace"
    if "error" in s or "5xx" in s:
        return "error_log"
    return "error_log"
