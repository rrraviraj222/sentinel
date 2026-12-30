"""
Investigation Planner
======================
Decides WHAT to investigate and in WHAT ORDER for a FULL_INCIDENT query.

Rules:
- Planner does NOT execute tools.
- Planner only decides investigation order and priority.
- Agents execute the actual tool calls.
- Planner is deterministic (keyword-based) — no LLM, no cost.

Input:
    user_query       str
    parsed_input     dict   (service_name, symptoms, time_range, etc.)
    service_profile  dict   (role, critical_dependencies, etc.)
    time_window      dict   (start_time, end_time, source)
    intent           str    (FULL_INCIDENT)
    dependency_map   dict   (edges)
    budget_status    dict   (remaining_rounds, agent_calls)

Output:
    InvestigationPlan (as dict)

Query type detection:
    deployment  → "after deploy", "MR", "rollout", "config change", "release"
    oom         → "OOM", "memory", "killed", "out of memory", "crash"
    latency     → "slow", "latency", "timeout", "deadline", "p99"
    error       → "error", "failing", "503", "500", "unavailable", "down"
    unknown     → anything else

Agent priority by query type:
    deployment  → code(high) → gcp(high) → k8s(medium) → knowledge(low)
    oom         → k8s(high)  → gcp(medium) → knowledge(medium) → code(low)
    latency     → gcp(high)  → k8s(medium) → knowledge(medium) → code(low)
    error       → gcp(high)  → k8s(high)   → knowledge(medium) → code(low)
    unknown     → k8s(high)  → gcp(high)   → code(medium) → knowledge(medium)
"""
from __future__ import annotations

from src.schemas.investigation_plan import InvestigationPlan, InvestigationStep
from src.intelligence.service_intelligence.failure_patterns import match_failure_patterns
from src.agents.planner.investigation_improvements import sanitize_investigation_input
from src.agents.planner.timestamp_utils import parse_incident_age_minutes

# ── Query type detection keywords ────────────────────────────────────────────

_DEPLOYMENT_KEYWORDS = [
    "deploy", "deployment", "release", "rollout", " mr ", "merge request",
    "config change", "configuration", "after deploy", "after release",
    "new version", "upgrade", "downgrade", "helm", "pipeline",
    "recent mr", "check mr", "mr#", "mr ",
]

_OOM_KEYWORDS = [
    "oom", "oomkilled", "out of memory", "memory", "killed", "crash",
    "crashloop", "exit code 137", "memory limit", "heap", "gc",
]

_LATENCY_KEYWORDS = [
    "slow", "latency", "timeout", "deadline", "p99", "p95", "response time",
    "high latency", "degraded", "performance", "throughput",
]

_ERROR_KEYWORDS = [
    "error", "failing", "fail", "503", "500", "502", "unavailable",
    "down", "outage", "not responding", "connection refused", "grpc",
]

# NOTE: RabbitMQ diagnostics are now integrated into GCP agent metrics queries
_RABBITMQ_KEYWORDS = [
    "queue", "backlog", "rabbitmq", "message", "broker",
]

def _detect_query_type(text: str) -> str:
    """Detect query type from combined query + symptoms text.
    
    RabbitMQ keywords are treated as error type (routes to GCP agent).
    """
    if any(kw in text for kw in _DEPLOYMENT_KEYWORDS):
        return "deployment"
    if any(kw in text for kw in _OOM_KEYWORDS):
        return "oom"
    if any(kw in text for kw in _LATENCY_KEYWORDS):
        return "latency"
    if any(kw in text for kw in _RABBITMQ_KEYWORDS):
        return "error"  # Route RabbitMQ issues to error investigation (GCP + K8s)
    if any(kw in text for kw in _ERROR_KEYWORDS):
        return "error"
    return "unknown"

# ── Agent step templates ──────────────────────────────────────────────────────

_STEP_TEMPLATES: dict[str, dict[str, dict]] = {
    "deployment": {
        "code": {
            "reason": "Deployment/config change detected — check recent MRs and diffs",
            "expected_signal": "deployment or config signal in recent MR",
            "priority": "high",
            "skip_if": "no recent deployment in last 2h",
        },
        "gcp": {
            "reason": "Check GCP logs and metrics for error spike after deployment",
            "expected_signal": "error_log or latency spike correlated with deploy time",
            "priority": "high",
            "skip_if": "",
        },
        "k8s": {
            "reason": "Check pod restarts and resource pressure after deployment",
            "expected_signal": "restart or oom signal",
            "priority": "medium",
            "skip_if": "no pod restarts found",
        },
        "knowledge": {
            "reason": "Check dependency map for downstream impact of deployment",
            "expected_signal": "dependency signal",
            "priority": "low",
            "skip_if": "no downstream services",
        },
    },
    "oom": {
        "k8s": {
            "reason": "OOM/memory signal — check pod OOMKilled events and memory limits",
            "expected_signal": "oom or restart signal",
            "priority": "high",
            "skip_if": "",
        },
        "gcp": {
            "reason": "Check GCP memory metrics and error logs for OOM pattern",
            "expected_signal": "memory spike or error_log",
            "priority": "medium",
            "skip_if": "",
        },
        "knowledge": {
            "reason": "Check if OOM in upstream service is causing downstream failures",
            "expected_signal": "dependency signal",
            "priority": "medium",
            "skip_if": "no upstream dependencies",
        },
        "code": {
            "reason": "Check recent code changes that may have increased memory usage",
            "expected_signal": "deployment signal",
            "priority": "low",
            "skip_if": "no recent deployment",
        },
    },
    "latency": {
        "gcp": {
            "reason": "Latency issue — check GCP traces and p99 metrics",
            "expected_signal": "latency or trace signal",
            "priority": "high",
            "skip_if": "",
        },
        "k8s": {
            "reason": "Check pod CPU pressure and resource limits causing latency",
            "expected_signal": "latency or restart signal",
            "priority": "medium",
            "skip_if": "",
        },
        "knowledge": {
            "reason": "Check dependency map for upstream latency propagation",
            "expected_signal": "dependency signal",
            "priority": "medium",
            "skip_if": "no upstream dependencies",
        },
        "code": {
            "reason": "Check recent code changes that may have introduced latency",
            "expected_signal": "deployment signal",
            "priority": "low",
            "skip_if": "no recent deployment",
        },
    },
    "error": {
        "gcp": {
            "reason": "Error/failure — check GCP error logs, error rate metrics, and RabbitMQ consumer metrics",
            "expected_signal": "error_log or consumer signal",
            "priority": "high",
            "skip_if": "",
        },
        "k8s": {
            "reason": "Check pod health, restarts, and probe failures",
            "expected_signal": "restart or error_log signal",
            "priority": "high",
            "skip_if": "",
        },

        "knowledge": {
            "reason": "Check dependency map for upstream service failures",
            "expected_signal": "dependency signal",
            "priority": "medium",
            "skip_if": "no upstream dependencies",
        },
        "code": {
            "reason": "Check recent deployments that may have introduced the error",
            "expected_signal": "deployment signal",
            "priority": "low",
            "skip_if": "no recent deployment",
        },
    },
    "unknown": {
        "k8s": {
            "reason": "Unknown issue — start with K8s pod health check",
            "expected_signal": "any signal",
            "priority": "high",
            "skip_if": "",
        },
        "gcp": {
            "reason": "Check GCP logs, metrics, and RabbitMQ consumer metrics for any anomaly",
            "expected_signal": "any signal",
            "priority": "high",
            "skip_if": "",
        },
        "code": {
            "reason": "Check recent code changes as potential cause",
            "expected_signal": "deployment signal",
            "priority": "medium",
            "skip_if": "no recent deployment",
        },
        "knowledge": {
            "reason": "Check dependency map and topology for context",
            "expected_signal": "dependency signal",
            "priority": "medium",
            "skip_if": "",
        },
    },
}

# Agent order by query type (determines step_id assignment)
# RabbitMQ is conditionally added based on incident age (skip if >15 min)
_AGENT_ORDER: dict[str, list[str]] = {
    "deployment": ["code", "gcp", "k8s", "knowledge"],
    "oom":        ["k8s", "gcp", "knowledge", "code"],
    "latency":    ["gcp", "k8s", "knowledge", "code"],
    "error":      ["gcp", "k8s", "knowledge", "code"],
    "unknown":    ["k8s", "gcp", "code", "knowledge"],
}

# Stop conditions by query type
_STOP_CONDITIONS: dict[str, list[str]] = {
    "deployment": [
        "Code agent finds deployment with high suspicion score (>= 0.8)",
        "T0 signal is 'deployment' with high confidence",
    ],
    "oom": [
        "K8s agent finds OOMKilled with high confidence",
        "T0 signal is 'oom' with high confidence",
    ],
    "latency": [
        "GCP agent finds latency spike correlated with deployment",
        "Dependency pivot finds upstream service with stronger signal",
    ],
    "error": [
        "Two agents agree on same root service",
        "T0 signal found with high confidence",
    ],
    "unknown": [
        "Two agents agree on same root service",
        "T0 signal found with high confidence",
        "Budget exhausted",
    ],
}


# ── Public API ────────────────────────────────────────────────────────────────

def plan(
    user_query: str,
    parsed_input: dict,
    service_profile: dict | None = None,
    time_window: dict | None = None,
    intent: str = "FULL_INCIDENT",
    dependency_map: dict | None = None,
    budget_status: dict | None = None,
) -> dict:
    service = parsed_input.get("service_name") or ""
    symptoms = parsed_input.get("symptoms") or []
    safe_query = sanitize_investigation_input(user_query)
    safe_symptoms = [sanitize_investigation_input(s) for s in symptoms]
    combined = (safe_query + " " + " ".join(safe_symptoms)).lower()

    query_type = _detect_query_type(combined)
    query_type = _adjust_for_profile(query_type, service_profile or {})

    steps = _build_steps(
        query_type, service, dependency_map or {}, 
        time_window=time_window,
        service_profile=service_profile,
    )
    stop_conditions = list(_STOP_CONDITIONS.get(query_type, _STOP_CONDITIONS["unknown"]))
    stop_conditions.append("Budget exhausted (max_graph_rounds reached)")
    fallback_steps = _build_fallback_steps(query_type)
    goal = _build_goal(user_query, service, query_type)
    confidence = "high" if query_type != "unknown" else "medium"
    reason = f"Query type detected as '{query_type}' from: '{user_query[:60]}'"

    return InvestigationPlan(
        goal=goal,
        reported_service=service,
        query_type=query_type,
        steps=steps,
        stop_conditions=stop_conditions,
        fallback_steps=fallback_steps,
        planner_confidence=confidence,
        planner_reason=reason,
    ).model_dump()


# ── Helpers ──────────────────────────────────────────────────────────────────




def _adjust_for_profile(query_type: str, profile: dict) -> str:
    """
    Adjust query type based on service profile dict (legacy path).
    E.g. if service is a worker/compute role, OOM is more likely.
    """
    role = (profile.get("role") or "").lower()
    if query_type == "unknown":
        if "worker" in role or "compute" in role or "consumer" in role:
            return "oom"
        if "api" in role or "gateway" in role:
            return "latency"
    return query_type



def _build_steps(
    query_type: str,
    service: str,
    dependency_map: dict,
    time_window: dict | None = None,
    service_profile: dict | None = None,
) -> list[InvestigationStep]:
    """Build ordered investigation steps for the query type."""
    templates = _STEP_TEMPLATES.get(query_type, _STEP_TEMPLATES["unknown"])
    order = _AGENT_ORDER.get(query_type, _AGENT_ORDER["unknown"])

    # Skip knowledge step if no dependency edges for this service
    edges = dependency_map.get("edges") or []
    has_deps = any(
        e.get("from") == service or e.get("to") == service
        for e in edges
        if not e.get("stale")
    )
    
    raw_steps = []
    for agent in order:
        tmpl = templates.get(agent, {})
        skip_if = tmpl.get("skip_if", "")

        # Skip knowledge if no dependencies
        if agent == "knowledge" and not has_deps and "no" in skip_if.lower():
            continue

        raw_steps.append({
            "agent":           agent,
            "reason":          tmpl.get("reason", f"Run {agent} agent"),
            "expected_signal": tmpl.get("expected_signal", ""),
            "priority":        tmpl.get("priority", "medium"),
            "skip_if":         skip_if,
        })

    # Assign sequential step_ids after filtering
    return [
        InvestigationStep(step_id=i + 1, **raw)
        for i, raw in enumerate(raw_steps)
    ]


def _build_fallback_steps(query_type: str) -> list[InvestigationStep]:
    """Fallback: run knowledge agent if primary steps yield no root cause."""
    if query_type in ("deployment", "oom"):
        return [InvestigationStep(
            step_id=99,
            agent="knowledge",
            reason="Fallback: check dependency map if primary agents found no root cause",
            expected_signal="dependency signal",
            priority="low",
            skip_if="",
        )]
    return []


def _build_goal(query: str, service: str, query_type: str) -> str:
    """Build a one-sentence investigation goal."""
    type_goals = {
        "deployment": f"Determine if a recent deployment caused the issue in {service}",
        "oom":        f"Find the OOM/memory root cause in {service} and its upstream dependencies",
        "latency":    f"Identify the source of latency degradation in {service}",
        "error":      f"Find the root cause of errors/failures in {service}",
        "unknown":    f"Investigate the reported issue in {service} and identify root cause",
    }
    return type_goals.get(query_type, f"Investigate: {query[:80]}")
