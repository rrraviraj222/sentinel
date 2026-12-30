from typing import Literal
from src.agents.k8s.schema import K8sFinding

K8sRoute = Literal[
    "deployments",
    "gcp",
    "code",
    "investigation_barrier",
]


def router_after_k8s(state: dict) -> K8sRoute:
    k8s_findings = state.get("k8s_findings") or {}
    if not k8s_findings:
        return "investigation_barrier"

    if isinstance(k8s_findings, list):
        finding = k8s_findings[0] if k8s_findings else {}
    else:
        finding = k8s_findings

    if finding.get("needs_gcp", False):
        return "gcp"
    if finding.get("needs_code", False):
        return "code"

    return "investigation_barrier"
