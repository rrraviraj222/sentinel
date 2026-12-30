from typing import Literal

KnowledgeRoute=Literal[
    "dependency_map",
    "topology",
    "incident",
    "needs_gcp",
    "needs_k8s",
    "needs_code",
    "enough",
]

def knowledge_routers(state:dict) -> KnowledgeRoute:
    knowledge_findings=state.get("knowledge_findings") or {}

    if knowledge_findings:
        if knowledge_findings.get("needs_gcp"):
            return "needs_gcp"
        if knowledge_findings.get("needs_k8s"):
            return "needs_k8s"
        if knowledge_findings.get("needs_code"):
            return "needs_code"
        return "enough"
    
    parsed= state.get("parsed_input",{})

    symptoms = " ".join(parsed.get("symptoms",[])).lower()

    if "dependency" in symptoms or "downstream" in symptoms:
        return "dependency_map"
    if "blast" in symptoms or "impact" in symptoms:
        return "topology"
    return "incident"
    
