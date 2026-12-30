"""
Blast Radius Detector
======================
Determines how many services, flows, and users are affected by the
current incident.

Input:
    root_service        str
    dependency_graph    dict   {"edges": [{"from": str, "to": str, "weight": float}]}
    related_incidents   list[dict]   (from incident_correlator)
    ranked_evidence     list[dict]
    active_alerts       list[dict]
    trace_failures      list[dict]   (from trace_comparator or GCP trace)

Output:
{
    "root_service":       str,
    "affected_services":  list[str],   # all services in blast radius
    "affected_flows":     list[str],   # logical flows/endpoints impacted
    "severity":           str,         # "low" | "medium" | "high" | "critical"
    "reason":             str,
    "confidence":         str,         # "low" | "medium" | "high"
    "rca_note":           str,         # human-readable note for RCA
    "downstream_depth":   int,         # max hops from root to leaf
    "critical_services":  list[str],   # gateway/auth/db/cache services in blast radius
}

Severity rules (first matching rule wins):
  CRITICAL  — user-facing gateway/API/auth in blast radius
  HIGH      — shared dependency (db/cache/auth/queue) affected
              OR 3+ services affected
              OR multiple critical flows affected
  MEDIUM    — 2 services affected OR evidence shows downstream errors
  LOW       — only root service affected OR single downstream

Confidence:
  high    — dependency graph available + trace failures confirm path
  medium  — dependency graph available OR trace failures
  low     — no graph, inferred from evidence only
"""
from __future__ import annotations

from collections import deque

# ── Service type classifiers ──────────────────────────────────────────────────

# Services matching these patterns are user-facing → CRITICAL
_GATEWAY_PATTERNS = [
    "gateway", "api-gateway", "ingress", "proxy", "frontend",
    "bff", "backend-for-frontend", "public-api", "external",
]

# Services matching these patterns are shared dependencies → HIGH
_SHARED_DEP_PATTERNS = [
    "postgres", "mysql", "redis", "memcache", "rabbitmq", "kafka",
    "elasticsearch", "mongo", "auth", "iam", "identity", "sso",
    "cache", "queue", "broker", "db", "database",
]

# Flow keywords extracted from service names / evidence
_FLOW_KEYWORDS = {
    "plan":       "plan creation flow",
    "outcome":    "outcome reporting flow",
    "audience":   "audience targeting flow",
    "auth":       "authentication flow",
    "payment":    "payment flow",
    "order":      "order processing flow",
    "search":     "search flow",
    "recommend":  "recommendation flow",
    "notify":     "notification flow",
    "report":     "reporting flow",
}

# Max BFS depth for downstream traversal
_MAX_DEPTH = 4


# ── Public API ────────────────────────────────────────────────────────────────

def detect(
    root_service: str,
    dependency_graph: dict | None = None,
    related_incidents: list[dict] | None = None,
    ranked_evidence: list[dict] | None = None,
    active_alerts: list[dict] | None = None,
    trace_failures: list[dict] | None = None,
) -> dict:
    """
    Detect blast radius for the current incident.

    Returns a BlastRadiusResult dict.
    """
    dep_graph   = dependency_graph or {}
    related     = related_incidents or []
    evidence    = ranked_evidence or []
    alerts      = active_alerts or []
    traces      = trace_failures or []

    # ── 1. Build affected services ────────────────────────────────────────────
    affected, depth, source = _build_affected_services(
        root_service, dep_graph, related, evidence, alerts, traces
    )

    # ── 2. Classify critical services ────────────────────────────────────────
    critical = _find_critical_services(affected)

    # ── 3. Infer affected flows ───────────────────────────────────────────────
    flows = _infer_affected_flows(affected, evidence)

    # ── 4. Determine severity ─────────────────────────────────────────────────
    severity, sev_reason = _classify_severity(
        root_service, affected, critical, flows, evidence, alerts
    )

    # ── 5. Confidence ─────────────────────────────────────────────────────────
    confidence = _score_confidence(dep_graph, traces, source)

    # ── 6. RCA note ───────────────────────────────────────────────────────────
    rca_note = _build_rca_note(root_service, affected, flows, severity, confidence)

    return {
        "root_service":      root_service,
        "affected_services": affected,
        "affected_flows":    flows,
        "severity":          severity,
        "reason":            sev_reason,
        "confidence":        confidence,
        "rca_note":          rca_note,
        "downstream_depth":  depth,
        "critical_services": critical,
    }


# ── Affected service discovery ────────────────────────────────────────────────

def _build_affected_services(
    root_service: str,
    dep_graph: dict,
    related: list[dict],
    evidence: list[dict],
    alerts: list[dict],
    traces: list[dict],
) -> tuple[list[str], int, str]:
    """
    Build the set of affected services from all available sources.

    Returns (affected_services, max_depth, source).
    """
    affected: set[str] = set()
    if root_service:
        affected.add(root_service)

    source = "evidence"
    max_depth = 0

    # Source 1: BFS over dependency graph (downstreams of root_service)
    edges = dep_graph.get("edges") or []
    if edges:
        downstream, depth = _bfs_downstream(root_service, edges)
        affected.update(downstream)
        max_depth = max(max_depth, depth)
        if downstream:
            source = "dependency_graph"

    # Source 2: Services from related incidents (blast radius from correlator)
    for inc in related:
        svc = inc.get("service") or ""
        root = inc.get("root_service") or ""
        if svc:
            affected.add(svc)
        if root:
            affected.add(root)
        if source == "evidence":
            source = "related_incidents"

    # Source 3: Services from ranked evidence
    for ev in evidence:
        svc = ev.get("service") or ""
        if svc:
            affected.add(svc)

    # Source 4: Services from active alerts
    for alert in alerts:
        svc = (alert.get("service") or "").lower()
        if svc:
            affected.add(svc)

    # Source 5: Services from trace failures
    for tf in traces:
        svc = tf.get("service") or ""
        if svc:
            affected.add(svc)
        if source == "evidence":
            source = "trace"

    # Remove empty strings
    affected.discard("")

    return sorted(affected), max_depth, source


def _bfs_downstream(root: str, edges: list[dict]) -> tuple[set[str], int]:
    """
    BFS from root following outgoing edges (services that root calls).
    Returns (downstream_services, max_depth).
    """
    # Build adjacency: service → list of downstreams it calls
    adj: dict[str, list[str]] = {}
    for edge in edges:
        if edge.get("stale"):
            continue
        frm = edge.get("from") or ""
        to  = edge.get("to") or ""
        if frm and to:
            adj.setdefault(frm, []).append(to)

    visited: set[str] = set()
    queue: deque[tuple[str, int]] = deque([(root, 0)])
    max_depth = 0

    while queue:
        current, depth = queue.popleft()
        if current in visited or depth > _MAX_DEPTH:
            continue
        visited.add(current)
        max_depth = max(max_depth, depth)
        for downstream in adj.get(current, []):
            if downstream not in visited:
                queue.append((downstream, depth + 1))

    visited.discard(root)  # root is not "downstream" of itself
    return visited, max_depth


# ── Critical service classification ──────────────────────────────────────────

def _find_critical_services(affected: list[str]) -> list[str]:
    """Return services in the blast radius that are gateways or shared deps."""
    critical: list[str] = []
    for svc in affected:
        svc_lower = svc.lower()
        if any(p in svc_lower for p in _GATEWAY_PATTERNS + _SHARED_DEP_PATTERNS):
            critical.append(svc)
    return critical


# ── Flow inference ────────────────────────────────────────────────────────────

def _infer_affected_flows(
    affected: list[str],
    evidence: list[dict],
) -> list[str]:
    """
    Infer logical flows from service names and evidence summaries.
    Returns deduplicated list of flow names.
    """
    flows: set[str] = set()

    # From service names
    for svc in affected:
        svc_lower = svc.lower()
        for keyword, flow_name in _FLOW_KEYWORDS.items():
            if keyword in svc_lower:
                flows.add(flow_name)

    # From evidence summaries
    for ev in evidence:
        summary = (ev.get("summary") or ev.get("description") or "").lower()
        for keyword, flow_name in _FLOW_KEYWORDS.items():
            if keyword in summary:
                flows.add(flow_name)

    return sorted(flows)


# ── Severity classification ───────────────────────────────────────────────────

def _classify_severity(
    root_service: str,
    affected: list[str],
    critical: list[str],
    flows: list[str],
    evidence: list[dict],
    alerts: list[dict],
) -> tuple[str, str]:
    """
    Classify severity. Returns (severity, reason).
    First matching rule wins.
    """
    n_affected = len(affected)

    # CRITICAL: user-facing gateway/API in blast radius
    gateways = [s for s in critical if any(p in s.lower() for p in _GATEWAY_PATTERNS)]
    if gateways:
        return "critical", (
            f"User-facing service(s) in blast radius: {', '.join(gateways[:3])}"
        )

    # HIGH: shared dependency (db/cache/auth/queue) affected
    shared_deps = [s for s in critical if any(p in s.lower() for p in _SHARED_DEP_PATTERNS)]
    if shared_deps:
        return "high", (
            f"Shared dependency in blast radius: {', '.join(shared_deps[:3])}"
        )

    # HIGH: 3+ services affected
    if n_affected >= 3:
        return "high", f"{n_affected} services affected"

    # HIGH: multiple critical flows
    if len(flows) >= 2:
        return "high", f"Multiple critical flows affected: {', '.join(flows[:3])}"

    # MEDIUM: 2 services affected
    if n_affected == 2:
        return "medium", f"2 services affected: {', '.join(affected[:2])}"

    # MEDIUM: downstream error evidence
    downstream_errors = [
        ev for ev in evidence
        if ev.get("evidence_role") in ("contributing_factor", "symptom")
        and ev.get("service") != root_service
    ]
    if downstream_errors:
        svcs = list({ev.get("service") for ev in downstream_errors if ev.get("service")})
        return "medium", f"Downstream error signals in: {', '.join(svcs[:3])}"

    # LOW: only root service or single downstream
    return "low", f"Only {root_service or 'root service'} affected"


# ── Confidence scoring ────────────────────────────────────────────────────────

def _score_confidence(
    dep_graph: dict,
    traces: list[dict],
    source: str,
) -> str:
    has_graph  = bool((dep_graph.get("edges") or []))
    has_traces = bool(traces)

    if has_graph and has_traces:
        return "high"
    if has_graph or has_traces:
        return "medium"
    if source in ("related_incidents",):
        return "medium"
    return "low"


# ── RCA note ──────────────────────────────────────────────────────────────────

def _build_rca_note(
    root_service: str,
    affected: list[str],
    flows: list[str],
    severity: str,
    confidence: str,
) -> str:
    if not affected:
        return ""

    n = len(affected)
    other = [s for s in affected if s != root_service]

    parts: list[str] = [
        f"Blast radius appears {severity}"
    ]

    if root_service and other:
        parts.append(
            f"because {root_service!r} is used by "
            f"{', '.join(other[:4])}"
        )
    elif n == 1:
        parts.append(f"— only {root_service!r} is affected")

    if flows:
        parts.append(f"affecting flows: {', '.join(flows[:3])}")

    return ". ".join(parts) + f". Confidence: {confidence}."
