"""
Evidence Planner
=================
LLM decides WHAT hypotheses to investigate.
Deterministic tool layer safely executes them.

No keyword lists — the LLM classifies evidence content.
_SOURCE_MATRIX defines telemetry sources + severity floor per hypothesis only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from pydantic import BaseModel, Field

from src.common.logger import get_logger

logger = get_logger()

# ── Types ─────────────────────────────────────────────────────────────────────

EvidenceSource = Literal["gcp_logs", "gmp_metrics", "k8s_events", "code", "traces"]
Priority = Literal["high", "medium", "low"]


@dataclass
class EvidenceRequest:
    need: str
    sources: list[EvidenceSource]
    aliases: list[str]
    metrics: list[str]
    priority: Priority
    reason: str
    severity_floor: str = "WARNING"

    def to_dict(self) -> dict:
        return {
            "need": self.need,
            "sources": self.sources,
            "aliases": self.aliases,
            "metrics": self.metrics,
            "priority": self.priority,
            "reason": self.reason,
            "severity_floor": self.severity_floor,
        }


# ── Source matrix ─────────────────────────────────────────────────────────────
# Maps hypothesis → telemetry sources, metrics, severity floor.
# No keywords — LLM classifies log content, not keyword matchers.

_SOURCE_MATRIX: dict[str, dict] = {
    "oom_or_memory_failure": {
        "sources": ["gcp_logs", "gmp_metrics", "k8s_events", "code"],
        "metrics": ["memory", "restarts"],
        "severity_floor": "WARNING",
        "reason": "Rule out resource exhaustion before ranking DB/S3 symptoms as root cause",
    },
    "cpu_saturation": {
        "sources": ["gmp_metrics", "gcp_logs", "k8s_events"],
        "metrics": ["cpu", "restarts"],
        "severity_floor": "WARNING",
        "reason": "CPU saturation can cause consumer stalls and timeout cascades",
    },
    "db_contention": {
        "sources": ["gcp_logs", "code"],
        "metrics": [],
        "severity_floor": "ERROR",
        "reason": "DB contention is often a symptom — confirm whether it preceded or followed other failures",
    },
    "external_artifact_missing": {
        "sources": ["gcp_logs", "code"],
        "metrics": [],
        "severity_floor": "ERROR",
        "reason": "Missing artifacts may be upstream cause or symptom of compute failure",
    },
    "async_consumer_failure": {
        "sources": ["gcp_logs", "k8s_events", "code"],
        "metrics": [],
        "severity_floor": "WARNING",
        "reason": "Consumer death is a key propagation mechanism — check all worker/compute aliases",
    },
    "process_crash": {
        "sources": ["gcp_logs", "k8s_events"],
        "metrics": ["restarts"],
        "severity_floor": "ERROR",
        "reason": "Process crash is a direct root cause signal",
    },
    "data_volume_growth": {
        "sources": ["gcp_logs", "code"],
        "metrics": [],
        "severity_floor": "WARNING",
        "reason": "Unbounded data growth causes OOM and query timeouts",
    },
    "dependency_unavailable": {
        "sources": ["gcp_logs", "k8s_events", "code"],
        "metrics": [],
        "severity_floor": "ERROR",
        "reason": "Upstream or downstream service unavailability can be root cause or amplifier",
    },
    "config_regression": {
        "sources": ["gcp_logs", "code"],
        "metrics": [],
        "severity_floor": "ERROR",
        "reason": "A recent config or infrastructure change may have introduced the failure",
    },
    "deployment_regression": {
        "sources": ["gcp_logs", "code"],
        "metrics": [],
        "severity_floor": "ERROR",
        "reason": "A code deployment may have introduced the defect",
    },
}

# ── LLM schema ────────────────────────────────────────────────────────────────

_HypothesisName = Literal[
    "oom_or_memory_failure", "cpu_saturation", "db_contention",
    "external_artifact_missing", "async_consumer_failure", "process_crash",
    "data_volume_growth", "dependency_unavailable", "config_regression",
    "deployment_regression",
]


class _HypothesisItem(BaseModel):
    name: _HypothesisName
    priority: Literal["high", "medium", "low"]
    reason: str = Field(description="One sentence: why this hypothesis fits this incident")


class _HypothesisPlan(BaseModel):
    hypotheses: list[_HypothesisItem] = Field(
        description="Ordered list of failure hypotheses to investigate, most likely first"
    )


_PLAN_PROMPT = """You are an SRE evidence planner. Your output drives real telemetry queries —
each selected hypothesis will trigger GCP log queries, K8s event fetches, and metric pulls.
Select only hypotheses worth the query cost given what is known about this incident.

Hypotheses (select by causal fit, not by keyword match):
- oom_or_memory_failure: a process exhausted available memory, causing termination or severe degradation
- cpu_saturation: CPU resources were fully consumed, starving other work
- db_contention: the database blocked progress due to locks, deadlocks, or serialisation conflicts
- external_artifact_missing: a required resource (file, record, entity, object) did not exist when accessed
- async_consumer_failure: a message queue consumer stopped processing, isolating the service from its work queue
- process_crash: the process terminated abnormally before completing its work
- data_volume_growth: accumulated data volume exceeded what the system could safely handle in memory or a single operation
- dependency_unavailable: a service this component calls was unreachable or returning errors
- config_regression: a configuration value is incorrect or was recently changed to a broken state
- deployment_regression: a code or artifact change introduced the defect

Priority definition:
- high: strong causal fit — this hypothesis directly explains the reported symptoms if true
- medium: plausible contributing factor — worth checking but not the primary explanation
- low: background check — low probability but consequence would be severe if missed

Reason field: one sentence explaining WHY this hypothesis fits THIS specific incident.
Do not repeat the hypothesis description. Reference the reported symptoms or service context.

Selection rules:
- Rank by causal likelihood given the query and symptoms, not by general frequency
- If the query mentions a specific symptom (e.g. consumer disconnect, grpc error, memory), that hypothesis is high
- Include at most 6 hypotheses
- Exclude hypotheses with no plausible connection to the reported incident

Service: {service}
Component types: {component_types}
User query: {query}
Symptoms: {symptoms}
Critical dependencies: {dependencies}"""


# ── Alias expansion ───────────────────────────────────────────────────────────


def expand_service_aliases(
    service_name: str,
    gcp_names: list[str] | None = None,
    k8s_names: list[str] | None = None,
    namespace: str = "production",
) -> list[str]:
    """Expand service name to all known aliases using registry components.

    Primary source: registry components map for the service.
    Fallback: GCP names + K8s names provided by caller.
    """
    aliases: list[str] = []
    seen: set[str] = set()

    def _add(name: str):
        n = name.strip()
        if n and n not in seen:
            seen.add(n)
            aliases.append(n)

    # Add explicit GCP/K8s names first (highest confidence)
    for n in (gcp_names or []):
        _add(n)
    for n in (k8s_names or []):
        _add(n)
    _add(service_name)

    # Expand from registry components (replaces suffix-based expansion)
    try:
        from src.pipeline.service_registry import _load
        reg = _load()
        services = reg.get(namespace, {}).get("services", {})
        row = services.get(service_name, {})
        components = row.get("components", {})
        for comp_name in components:
            _add(comp_name)
    except Exception:
        pass

    logger.info(f"[evidence_plan] expanded_aliases service={service_name} aliases={aliases}")
    return aliases


def resolve_query_targets(
    service_name: str,
    namespace: str,
    gcp_names: list[str] | None = None,
    k8s_names: list[str] | None = None,
) -> tuple[list[str], dict]:
    from src.graph.intelligence.service_component_resolver import resolve_service_components

    explicit: list[str] = []
    seen: set[str] = set()
    for n in (gcp_names or []) + (k8s_names or []):
        n = n.strip()
        if n and n not in seen:
            seen.add(n)
            explicit.append(n)

    resolution = resolve_service_components(service_name=service_name, namespace=namespace)
    query_names = list(resolution.get("query_names") or [])

    if resolution.get("source") in ("registry_only", "fallback") or not query_names:
        try:
            from src.pipeline.service_registry import _load
            reg_services = _load().get(namespace, {}).get("services", {})
            row = reg_services.get(service_name, {})
            stored_components = row.get("components", {})
            if stored_components:
                registry_names = list(stored_components.keys())
                merged: list[str] = []
                seen_m: set[str] = set(query_names)
                for n in registry_names:
                    if n not in seen_m:
                        merged.append(n)
                        seen_m.add(n)
                if merged:
                    query_names = merged + [n for n in query_names if n not in set(merged)]
                    logger.info(
                        f"[evidence_plan] registry_component_fallback "
                        f"service={service_name} components={registry_names}"
                    )
        except Exception:
            pass

    def _is_valid_k8s_name(name: str) -> bool:
        import re
        return bool(name) and bool(re.match(r'^[a-z0-9][a-z0-9\-]*[a-z0-9]$', name)) and ' ' not in name

    for n in explicit:
        if _is_valid_k8s_name(n) and n not in query_names:
            query_names.insert(0, n)

    if service_name and service_name not in query_names:
        query_names.append(service_name)

    seen_final: set[str] = set()
    query_names = [n for n in query_names if not (n in seen_final or seen_final.add(n))]

    # Order: real component names first (those matching the canonical service prefix),
    # then the parent service name, then any other aliases. This ensures adaptive
    # pruning in gcp_node queries real GCP container names before phantom aliases.
    canonical_prefix = service_name.replace("-", "")
    def _sort_key(name: str) -> tuple:
        if name.startswith(service_name):
            return (0, name)  # exact prefix matches first
        if name == service_name:
            return (1, name)  # parent service name
        return (2, name)      # other aliases (phantom, abbreviated)
    query_names.sort(key=_sort_key)

    logger.info(
        f"[evidence_plan] runtime_targets service={service_name} "
        f"targets={query_names} source={resolution.get('source')}"
    )
    return query_names, resolution


def expand_and_validate_aliases(
    service_name: str,
    namespace: str,
    gcp_names: list[str] | None = None,
    k8s_names: list[str] | None = None,
) -> list[str]:
    names, _ = resolve_query_targets(service_name, namespace, gcp_names, k8s_names)
    return names


# ── LLM hypothesis planner ────────────────────────────────────────────────────

def _llm_plan_hypotheses(
    service_name: str,
    user_query: str,
    symptoms: list[str] | None,
    criticality_profile: dict | None,
    component_types: list[str] | None,
) -> list[_HypothesisItem]:
    """Single LLM call to select and prioritise failure hypotheses."""
    from langchain_core.prompts import ChatPromptTemplate
    from src.core.llm import get_chat_llm

    deps = list((criticality_profile or {}).get("critical_dependencies", {}).keys())
    prompt = ChatPromptTemplate.from_messages([
        ("system", _PLAN_PROMPT),
        ("human", "Select the failure hypotheses to investigate."),
    ])
    llm = get_chat_llm().with_structured_output(_HypothesisPlan)
    result: _HypothesisPlan = (prompt | llm).invoke({
        "service": service_name,
        "component_types": ", ".join(component_types or ["unknown"]),
        "query": user_query or "",
        "symptoms": ", ".join(symptoms or []),
        "dependencies": ", ".join(deps) if deps else "unknown",
    })
    return result.hypotheses


def _make_request(need: str, aliases: list[str], priority: Priority, reason: str = "") -> EvidenceRequest:
    matrix = _SOURCE_MATRIX[need]
    return EvidenceRequest(
        need=need,
        sources=matrix["sources"],
        aliases=aliases,
        metrics=matrix.get("metrics", []),
        priority=priority,
        reason=reason or matrix["reason"],
        severity_floor=matrix.get("severity_floor", "WARNING"),
    )


# ── Public planners ───────────────────────────────────────────────────────────

def build_evidence_plan(
    service_name: str,
    gcp_names: list[str] | None = None,
    k8s_names: list[str] | None = None,
    symptoms: list[str] | None = None,
    existing_findings: dict | None = None,
    criticality_profile: dict | None = None,
    resolved_aliases: list[str] | None = None,
    user_query: str = "",
) -> list[EvidenceRequest]:
    """LLM selects hypotheses. Falls back to safe defaults on LLM failure."""
    query_targets = resolved_aliases if resolved_aliases else expand_service_aliases(
        service_name, gcp_names, k8s_names
    )
    try:
        hypotheses = _llm_plan_hypotheses(
            service_name=service_name,
            user_query=user_query,
            symptoms=symptoms,
            criticality_profile=criticality_profile,
            component_types=None,
        )
        requests = [
            _make_request(h.name, query_targets, h.priority, h.reason)
            for h in hypotheses
            if h.name in _SOURCE_MATRIX
        ]
        logger.info(
            f"[evidence_plan] llm_plan service={service_name} "
            f"hypotheses={[h.name for h in hypotheses]}"
        )
        return requests
    except Exception as e:
        logger.warning(f"[evidence_plan] llm_plan_failed={e} — using safe defaults")
        return [
            _make_request("oom_or_memory_failure", query_targets, "high"),
            _make_request("async_consumer_failure", query_targets, "high"),
            _make_request("process_crash", query_targets, "medium"),
            _make_request("dependency_unavailable", query_targets, "medium"),
        ]


# Keep for backward compatibility
def build_evidence_plan_with_llm(
    user_query: str,
    service_name: str,
    gcp_names: list[str] | None = None,
    k8s_names: list[str] | None = None,
    symptoms: list[str] | None = None,
    existing_findings: dict | None = None,
    criticality_profile: dict | None = None,
) -> list[EvidenceRequest]:
    return build_evidence_plan(
        service_name=service_name,
        gcp_names=gcp_names,
        k8s_names=k8s_names,
        symptoms=symptoms,
        existing_findings=existing_findings,
        criticality_profile=criticality_profile,
        user_query=user_query,
    )


# ── Component-type observability profiles ────────────────────────────────────
# Infrastructure routing only — which METRICS to pull per component type.
# Hypotheses are selected by the LLM, not hardcoded here.

_COMPONENT_METRICS: dict[str, list[str]] = {
    "api":            ["latency", "cpu", "restarts"],
    "worker_compute": ["memory", "restarts", "cpu"],
    "gateway":        ["latency", "cpu"],
    "query":          ["latency", "cpu", "memory"],
    "scheduler":      ["restarts", "cpu"],
    "batch":          ["memory", "cpu", "restarts"],
    "unknown":        ["memory", "cpu", "restarts"],
}

# Severity floor per component type — infrastructure fact, not a judgment.
# Workers emit critical signals at WARNING (e.g. .NET OOM, consumer death).
# API components emit structured errors at ERROR level.
_COMPONENT_SEVERITY: dict[str, str] = {
    "api":            "ERROR",
    "worker_compute": "WARNING",
    "gateway":        "ERROR",
    "query":          "ERROR",
    "scheduler":      "ERROR",
    "batch":          "WARNING",
    "unknown":        "WARNING",
}


def get_component_signal_profile(component_type: str) -> dict:
    """Returns infrastructure routing for a component type.
    Metrics and severity only — hypotheses come from LLM."""
    return {
        "metrics": _COMPONENT_METRICS.get(component_type, _COMPONENT_METRICS["unknown"]),
        "severity_floor": _COMPONENT_SEVERITY.get(component_type, "WARNING"),
    }


def build_component_evidence_plan(
    components: list[dict],
    criticality_profile: dict | None = None,
    symptoms: list[str] | None = None,
    existing_findings: dict | None = None,
) -> list[EvidenceRequest]:
    """
    LLM-driven per-component evidence plan.
    The LLM selects hypotheses based on component types and service context.
    Only infrastructure routing (severity floor, metrics) is deterministic.
    """
    if not components:
        return []

    # Let LLM decide hypotheses based on component types and context
    component_types = list({c.get("type", "unknown") for c in components})
    service_name = components[0].get("name", "").rsplit("-", 1)[0] if components else "unknown"

    try:
        hypotheses = _llm_plan_hypotheses(
            service_name=service_name,
            user_query="",
            symptoms=symptoms,
            criticality_profile=criticality_profile,
            component_types=component_types,
        )
    except Exception as e:
        logger.warning(f"[evidence_plan] component llm_plan_failed={e} — using safe defaults")
        # Safe fallback — covers the most common failure modes
        hypotheses = [
            _HypothesisItem(name="oom_or_memory_failure", priority="high", reason="default"),
            _HypothesisItem(name="async_consumer_failure", priority="high", reason="default"),
            _HypothesisItem(name="process_crash", priority="medium", reason="default"),
            _HypothesisItem(name="dependency_unavailable", priority="medium", reason="default"),
        ]

    requests: list[EvidenceRequest] = []

    for comp in components:
        comp_name = comp.get("name", "")
        comp_type = comp.get("type", "unknown")
        containers = comp.get("containers", [comp_name])
        profile = get_component_signal_profile(comp_type)

        aliases = list(dict.fromkeys([comp_name] + containers))

        for h in hypotheses:
            if h.name in _SOURCE_MATRIX:
                req = _make_request(h.name, aliases, h.priority, h.reason)
                req.severity_floor = profile["severity_floor"]
                requests.append(req)

    # Deduplicate — same hypothesis+alias combination only once
    seen: set[str] = set()
    deduped: list[EvidenceRequest] = []
    for req in requests:
        key = f"{req.need}:{'|'.join(req.aliases)}"
        if key not in seen:
            seen.add(key)
            deduped.append(req)
    requests = deduped

    logger.info(
        f"[evidence_plan] component_plan components={[c.get('name') for c in components]} "
        f"requests={[r.need for r in requests]}"
    )
    return requests
