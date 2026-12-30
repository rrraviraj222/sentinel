from src.schemas.agent_finding import AgentFinding, EvidenceItem  # noqa: F401

# Backward-compat alias — existing imports of KnowledgeFinding still work
KnowledgeFinding = AgentFinding
KnowledgeEvidence = EvidenceItem
