from src.schemas.agent_finding import AgentFinding, EvidenceItem  # noqa: F401

# Backward-compat alias — existing imports of K8sFinding still work
K8sFinding = AgentFinding
K8sEvidence = EvidenceItem
