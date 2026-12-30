"""
GCP Agent Schema
=================
Re-exports canonical AgentFinding + EvidenceItem from src.schemas.agent_finding.
GCPFinding and GCPEvidence are aliases for backward compatibility.
"""
from src.schemas.agent_finding import AgentFinding, EvidenceItem

# Backward-compat aliases
GCPFinding  = AgentFinding
GCPEvidence = EvidenceItem

__all__ = ["GCPFinding", "GCPEvidence", "AgentFinding", "EvidenceItem"]
