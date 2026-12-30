from src.schemas.agent_finding import AgentFinding, EvidenceItem  # noqa: F401

# Backward-compat alias — existing imports of CodeFinding still work
CodeFinding = AgentFinding
CodeEvidence = EvidenceItem
