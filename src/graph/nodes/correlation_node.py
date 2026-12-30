"""
Correlation Node
=================
Runs after: similar_incidents
Runs before: investigation_planner

Correlates the current incident with recent incident memory to detect
whether multiple failures share a common root cause (blast radius).

Also clusters any active alerts passed in state["active_alerts"].

State reads:
    canonical_service_name / parsed_input.service_name
    t0_candidate          (optional)
    dependency_pivot_result (optional)
    ranked_evidence       (for signals and error keywords)
    active_alerts         (optional list of alert dicts)
    similar_incidents     (from similar_incidents_node)

State writes:
    correlation_result    dict   — CorrelationResult
    alert_clusters        list[dict]   — AlertCluster dicts
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.intelligence.correlation.incident_correlator import correlate
from src.intelligence.correlation.alert_clusterer import cluster_alerts
from src.core.node_events import node_started, node_completed
from src.core.event_stream import Stage

logger = get_logger()

_EMPTY_RESULT = {
    "related_incidents":      [],
    "shared_root_service":    "",
    "shared_signals":         [],
    "blast_radius":           [],
    "correlation_confidence": "low",
    "correlation_score":      0.0,
    "correlation_reasons":    [],
    "rca_note":               "",
}


@safe_node("correlation", fallback={
    "correlation_result": _EMPTY_RESULT,
    "alert_clusters": [],
})
def correlation_node(state: IncidentState) -> dict:
    run_id = state.get("run_id") or ""
    node_started(run_id, Stage.SIMILAR_INCIDENTS, "Correlating with recent incidents")

    parsed  = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or parsed.get("service_name")
        or ""
    )

    # Root service from pivot or T0
    pivot       = state.get("dependency_pivot_result") or {}
    t0          = state.get("t0_candidate") or {}
    root_service = pivot.get("root_service") or t0.get("t0_service") or service

    # Signals and keywords from ranked evidence
    ranked_ev = state.get("ranked_evidence") or []
    signals = list({
        (ev.get("signal_type") or ev.get("signal") or "").lower()
        for ev in ranked_ev
        if ev.get("signal_type") or ev.get("signal")
    } - {""})

    error_keywords = _extract_keywords(ranked_ev)

    # Causal chain
    causal_raw = pivot.get("causal_chain") or state.get("dependency_causal_chain") or []
    causal_chain = [c.get("service", "") for c in causal_raw if isinstance(c, dict) and c.get("service")]

    # Deployment hash from code findings
    code_findings = state.get("code_findings") or {}
    deployment_hash = _extract_deployment_hash(code_findings)

    # Run correlation
    result = correlate(
        service=service,
        root_service=root_service,
        signals=signals,
        causal_chain=causal_chain,
        error_keywords=error_keywords,
        deployment_hash=deployment_hash,
    )

    # Cluster active alerts if provided
    active_alerts = state.get("active_alerts") or []
    clusters = cluster_alerts(active_alerts) if active_alerts else []

    n_related = len(result.get("related_incidents", []))
    n_clusters = len(clusters)
    conf = result.get("correlation_confidence", "low")

    logger.info(
        f"[correlation] service={service} root={root_service} "
        f"related={n_related} clusters={n_clusters} confidence={conf}"
    )

    node_completed(
        run_id, Stage.SIMILAR_INCIDENTS,
        f"Correlation: {n_related} related incident(s), {n_clusters} alert cluster(s), confidence={conf}",
        metadata={"related": n_related, "clusters": n_clusters, "confidence": conf},
    )

    return {
        "correlation_result": result,
        "alert_clusters":     clusters,
    }


def _extract_keywords(ranked_ev: list[dict]) -> list[str]:
    keywords: list[str] = []
    seen: set[str] = set()
    _PATTERNS = [
        "oomkilled", "exit code 137", "crashloopbackoff",
        "connection refused", "timeout", "consumer disconnected",
        "memory limit", "tls", "deployment", "config change",
    ]
    for ev in ranked_ev[:20]:
        summary = (ev.get("summary") or "").lower()
        for kw in _PATTERNS:
            if kw in summary and kw not in seen:
                seen.add(kw)
                keywords.append(kw)
    return keywords[:8]


def _extract_deployment_hash(code_findings: dict) -> str:
    """Extract MR/commit hash from code agent findings."""
    for ev in (code_findings.get("evidence") or []):
        for field in ("deployment_hash", "commit_hash", "mr_hash", "mr_id"):
            val = ev.get(field) or ""
            if val:
                return str(val)[:40]
    return ""
