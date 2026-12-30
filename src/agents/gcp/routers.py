from typing import Literal

GCPRoute=Literal[
    "trace",
    "logs",
    "metrics",
    "latency",
    "external_dependency",
    "enough",
    "needs_k8s",
    "needs_code",
    "needs_knowledge"
]

def gcp_routers(state:dict) -> GCPRoute:
    parsed=state.get("parsed_input",{})
    gcp_findings=state.get("gcp_findings") or {}

    if gcp_findings:
        if gcp_findings.get("needs_k8s"):
            return "needs_k8s"
        if gcp_findings.get("needs_code"):
            return "needs_code"
        if gcp_findings.get("needs_knowledge"):
            return "needs_knowledge"
        return "enough"
    
    trace_ids=parsed.get("trace_id") or state.get("trace_id") or []
    symptoms = parsed.get("symptoms") or []

    symptom_txt = " ".join(symptoms).lower()

    if trace_ids:
        return "trace"
    if any(x in symptom_txt for x in ["latency","slow","timeout","p95","p99"]):
        return "latency"
    if any(x in symptom_txt for x in ["cpu","memory","restart","oom","pod"]):
        return "metrics"
    if any(x in symptom_txt for x in ["external","third party","dependency","api",]):
        return "external_dependency"
    return "logs"
    
