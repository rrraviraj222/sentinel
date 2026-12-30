"""
Common Agent Response Contract
================================
Single schema used by all agents (K8s, GCP, Code, Knowledge, Incident).

Agents build an AgentResponse via build_response().
UI renders it via render_agent_response() in ui/response_renderer.py.

The contract carries:
- Structured sections (typed, collapsible)
- Evidence list
- Next checks
- Metadata

Query-type drives the UI layout — not the agent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


# ── Section types ─────────────────────────────────────────────────────────────

SECTION_TYPES = {
    "summary",      # plain text summary
    "table",        # tabular data (list of dicts or plain text)
    "findings",     # anomaly/issue findings
    "warnings",     # warning-level items
    "errors",       # error-level items
    "timeline",     # chronological events
    "raw",          # raw text (logs, queries, etc.) — always collapsed
    "chart",        # metric chart data
    "actions",      # recommended actions / next checks
    "code",         # code diff or snippet
    "diff",         # MR diff
    "metrics",      # metric values
    "inventory",    # pod/deployment/service list
}

# ── Query types ───────────────────────────────────────────────────────────────

QUERY_TYPES = {
    "pods",         # K8s pod inventory
    "logs",         # K8s / GCP pod logs
    "events",       # K8s namespace events
    "hpa",          # K8s HPA status
    "deployments",  # K8s deployment list
    "metrics",      # Prometheus / GMP metrics
    "trace",        # GCP distributed trace
    "deployment",   # Code deployment history
    "code",         # Code search / MR / diff
    "knowledge",    # Dependency / runbook / topology
    "rca",          # Full incident RCA
    "investigation",# Generic investigation
}


@dataclass
class Section:
    title: str
    type: str           # one of SECTION_TYPES
    content: Any        # str, list, dict — depends on type
    collapsed: bool = True
    severity: str = ""  # critical / error / warning / info


@dataclass
class AgentResponse:
    # Identity
    title: str
    mode: str           # K8S_ONLY | GCP_ONLY | CODE_ONLY | KNOWLEDGE_ONLY | FULL_INCIDENT
    agent: str          # k8s | gcp | code | knowledge | incident
    query_type: str     # one of QUERY_TYPES

    # Core content
    summary: str
    status: str         # success | partial | failed
    confidence: str     # low | medium | high

    # Structured sections (ordered — UI renders in order)
    sections: list[Section] = field(default_factory=list)

    # Evidence and actions
    evidence: list[dict] = field(default_factory=list)
    next_checks: list[str] = field(default_factory=list)

    # Agent-specific payload (pod_inventory, log_summary, etc.)
    payload: dict = field(default_factory=dict)

    # Metadata
    metadata: dict = field(default_factory=dict)

    def add_section(
        self,
        title: str,
        type: str,
        content: Any,
        collapsed: bool = True,
        severity: str = "",
    ) -> "AgentResponse":
        """Fluent builder — add a section and return self."""
        self.sections.append(Section(
            title=title,
            type=type,
            content=content,
            collapsed=collapsed,
            severity=severity,
        ))
        return self

    def to_dict(self) -> dict:
        return {
            "title":       self.title,
            "mode":        self.mode,
            "agent":       self.agent,
            "query_type":  self.query_type,
            "summary":     self.summary,
            "status":      self.status,
            "confidence":  self.confidence,
            "sections":    [
                {
                    "title":     s.title,
                    "type":      s.type,
                    "content":   s.content,
                    "collapsed": s.collapsed,
                    "severity":  s.severity,
                }
                for s in self.sections
            ],
            "evidence":    self.evidence,
            "next_checks": self.next_checks,
            "payload":     self.payload,
            "metadata":    self.metadata,
        }


def build_response(
    title: str,
    mode: str,
    agent: str,
    query_type: str,
    summary: str,
    status: str = "success",
    confidence: str = "high",
    evidence: Optional[list[dict]] = None,
    next_checks: Optional[list[str]] = None,
    payload: Optional[dict] = None,
    metadata: Optional[dict] = None,
) -> AgentResponse:
    """Convenience constructor."""
    return AgentResponse(
        title=title,
        mode=mode,
        agent=agent,
        query_type=query_type,
        summary=summary,
        status=status,
        confidence=confidence,
        evidence=evidence or [],
        next_checks=next_checks or [],
        payload=payload or {},
        metadata=metadata or {},
    )
