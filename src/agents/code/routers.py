from typing import Literal

CodeRoute=Literal[
    "mrs",
    "diff",
    "search",
    "needs_gcp",
    "needs_k8s",
    "enough",
]

def code_routers(state:dict) -> CodeRoute:
    code_findings=state.get("code_findings") or {}

    if code_findings:
        if code_findings.get("needs_gcp"):
            return "needs_gcp"
        if code_findings.get("needs_k8s"):
            return "needs_k8s"
        return "enough"
    
    symptoms = " ".join(state.get("parsed_input",{}).get("symptoms",[])).lower()

    if "deploy" in symptoms or "release" in symptoms:
        return "mrs"
    if "change" in symptoms or "code" in symptoms:
        return "diff"
    return "search"
    
