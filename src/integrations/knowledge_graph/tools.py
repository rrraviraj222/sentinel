"""
LangChain tool wrappers for the knowledge graph.

All @tool decorated functions live here.
Pure logic lives in dependency_map.py, integration_tests.py.
"""

from langchain_core.tools import tool


# ── Runtime dependency learning tools ─────────────────────────────────────────

@tool
def learn_runtime_dependency(
    source_service: str,
    target_service: str,
    endpoint: str = "",
    method: str = "",
    protocol: str = "unknown",
    trace_id: str = "",
) -> str:
    """Learn/update a dependency edge from a live runtime trace."""
    from src.integrations.knowledge_graph.dependency_core import learn_from_runtime_trace

    edge = learn_from_runtime_trace(
        source_service=source_service,
        target_service=target_service,
        endpoint=endpoint,
        method=method,
        protocol=protocol,
        trace_id=trace_id,
    )

    return (
        f"Runtime dependency learned:\n"
        f"{edge['from']} \u2192 {edge['to']} via {edge.get('endpoint') or 'unknown endpoint'}\n"
        f"Confidence: {edge.get('confidence')} ({edge.get('confidence_label')})"
    )


@tool
def store_incident_memory_tool(
    title: str,
    impacted_services: list[str],
    symptoms: list[str],
    root_cause: str,
    mitigation: str,
    resolution: str = "",
) -> str:
    """Store an incident with its root cause, mitigation and resolution for future learning."""
    from  src.integrations.knowledge_graph.dependency_core import store_incident_memory
    memory = store_incident_memory(
        title=title, impacted_services=impacted_services, symptoms=symptoms,
        root_cause=root_cause, mitigation=mitigation, resolution=resolution,
    )
    return f"Stored incident memory {memory['id']}"


@tool
def recommend_mitigations_tool(
    impacted_services: list[str],
    symptoms: list[str],
) -> str:
    """Recommend mitigations from historical incidents matching current services and symptoms."""
    from  src.integrations.knowledge_graph.dependency_core import format_mitigation_recommendations
    return format_mitigation_recommendations(impacted_services, symptoms)


@tool
def create_graph_snapshot_tool(reason: str = "") -> str:
    """Create a snapshot of the current dependency graph topology."""
    from  src.integrations.knowledge_graph.dependency_core import create_graph_snapshot
    snap = create_graph_snapshot(reason=reason)
    return f"Snapshot created at {snap['created_at']} ({len(snap['edges'])} edges)"


@tool
def compare_snapshots_tool(older_timestamp: str, newer_timestamp: str) -> str:
    """Compare topology changes between two timestamps."""
    from  src.integrations.knowledge_graph.dependency_core import format_graph_changes
    return format_graph_changes(older_timestamp, newer_timestamp)


@tool
def historical_causal_chain_tool(root_service: str, timestamp: str) -> str:
    """Build causal chain using historical topology at a given timestamp."""
    from  src.integrations.knowledge_graph.dependency_core import build_historical_causal_chain
    return build_historical_causal_chain(root_service=root_service, timestamp=timestamp)


@tool
def register_deployment_tool(
    service: str,
    commit_id: str,
    deployed_at: str,
    author: str = "",
    mr_title: str = "",
) -> str:
    """Register a service deployment with commit, author and MR metadata."""
    from  src.integrations.knowledge_graph.dependency_core import register_deployment
    dep = register_deployment(
        service=service, commit_id=commit_id, deployed_at=deployed_at,
        author=author, mr_title=mr_title,
    )
    return f"Registered deployment for {service} commit={dep['commit_id']}"


@tool
def correlate_incident_with_deployments_tool(impacted_services: list[str]) -> str:
    """Correlate an incident with recent deployments to find likely change-related root causes."""
    from  src.integrations.knowledge_graph.dependency_core import format_deployment_correlations
    return format_deployment_correlations(impacted_services)


@tool
def build_causal_chain_tool(root_service: str) -> str:
    """Build downstream incident impact chain from a root service."""
    from  src.integrations.knowledge_graph.dependency_core import format_causal_chain_downstream
    return format_causal_chain_downstream(root_service=root_service)


@tool
def generate_mermaid_causal_graph_tool(root_service: str) -> str:
    """Generate a Mermaid diagram of the causal impact chain from a root service."""
    from  src.integrations.knowledge_graph.dependency_core import generate_mermaid_causal_graph
    return generate_mermaid_causal_graph(root_service=root_service)


@tool
def infer_probable_root_cause_tool(impacted_services: list[str]) -> str:
    """Infer the most likely root cause service from a list of impacted services."""
    from  src.integrations.knowledge_graph.dependency_core import infer_probable_root_cause
    result = infer_probable_root_cause(impacted_services=impacted_services)
    if not result:
        return "No probable root cause found."
    return f"Probable root cause: {result['service']} (score={result['score']})"


@tool
def predict_incident_risk_tool(
    impacted_services: list[str],
    symptoms: list[str],
) -> str:
    """Predict probable incident risk for services based on current symptoms."""
    from  src.integrations.knowledge_graph.dependency_core import format_incident_predictions
    return format_incident_predictions(
        impacted_services=impacted_services,
        symptoms=symptoms,
    )


@tool
def store_incident_pattern_tool(
    incident_services: list[str],
    symptoms: list[str],
    root_cause: str = "",
) -> str:
    """Store a recurring incident pattern for future similarity matching."""
    from  src.integrations.knowledge_graph.dependency_core import store_incident_pattern
    fingerprint = store_incident_pattern(
        incident_services=incident_services,
        symptoms=symptoms,
        root_cause=root_cause,
    )
    return f"Incident pattern stored: {fingerprint}"


@tool
def find_similar_incidents_tool(
    incident_services: list[str],
    symptoms: list[str],
) -> str:
    """Find historically similar incidents by service and symptom overlap."""
    from  src.integrations.knowledge_graph.dependency_core import format_similar_incidents
    return format_similar_incidents(
        incident_services=incident_services,
        symptoms=symptoms,
    )


@tool
def get_temporal_dependencies(service_name: str, timestamp: str) -> str:
    """Get dependencies observed around a specific timestamp."""
    from  src.integrations.knowledge_graph.dependency_core import format_temporal_dependencies
    return format_temporal_dependencies(service_name=service_name, timestamp=timestamp)


@tool
def analyze_dependency_evolution_tool(service_name: str) -> str:
    """Analyze how a service's dependencies have evolved over time."""
    from  src.integrations.knowledge_graph.dependency_core import format_dependency_evolution
    return format_dependency_evolution(service_name=service_name)


@tool
def analyze_deployment_aware_rca(incident_services: list[str]) -> str:
    """Analyze RCA with deployment correlation — correlates recent deployments with incident services."""
    from  src.integrations.knowledge_graph.dependency_core import format_deployment_aware_rca
    return format_deployment_aware_rca(incident_services=incident_services)


@tool
def analyze_causal_chain(incident_services: list[str]) -> str:
    """Analyze likely root-cause propagation chain for a list of impacted services."""
    from  src.integrations.knowledge_graph.dependency_core import format_causal_chain_analysis
    return format_causal_chain_analysis(incident_services=incident_services)


@tool
def get_dependency_map_with_confidence() -> str:
    """Show dependency map with confidence and stale edge status."""
    from  src.integrations.knowledge_graph.dependency_core import format_dependency_map_with_confidence

    return format_dependency_map_with_confidence()


@tool
def explain_dependency_between_services(
    source_service: str,
    target_service: str,
) -> str:
    """Explain how one service depends on another."""
    from  src.integrations.knowledge_graph.dependency_core import explain_service_dependency

    return explain_service_dependency(source_service, target_service)


@tool
def refresh_dependency_staleness() -> str:
    """Refresh stale status and confidence for all dependency edges."""
    from  src.integrations.knowledge_graph.dependency_core import refresh_stale_edges

    result = refresh_stale_edges()
    return (
        f"Dependency staleness refreshed:\n"
        f"- Active edges: {result['active_edges']}\n"
        f"- Stale edges:  {result['stale_edges']}\n"
        f"- Total edges:  {result['total_edges']}"
    )


@tool
def get_service_blast_radius(
    service_name: str,
    max_depth: int = 4,
) -> str:
    """Show blast radius and cascading impact analysis for a service."""
    from  src.integrations.knowledge_graph.dependency_core import format_blast_radius

    return format_blast_radius(service_name=service_name, max_depth=max_depth)


# ── Dependency map tools ──────────────────────────────────────────────────────

@tool
def get_service_dependency_map() -> str:
    """Get the platform service dependency map showing which service calls which.
    Returns cached map instantly. Seeded by bootstrap on startup."""
    from  src.integrations.knowledge_graph.dependency_map import load_map, format_map
    from  src.integrations.knowledge_graph.log import kg_log

    dep_map = load_map()
    if not dep_map.get("services"):
        return "Dependency map cache is empty. Bootstrap runs on startup — try again in a moment."

    kg_log.info("Returning cached dependency map", services=len(dep_map.get("services", {})))
    return format_map(dep_map)


@tool
def build_service_dependency_map(scope: str = "all") -> str:
    """Build service dependency map by scanning source code (fallback method).
    Prefer build_dependency_map_from_integration_tests — it uses real GCP traces.
    Use this only when integration tests are not available.
    scope: 'all' or comma-separated service names."""
    from  src.integrations.knowledge_graph.dependency_map import build_from_source_code
    return build_from_source_code(scope)


@tool
def enrich_dependency_map_endpoints() -> str:
    """Enrich the dependency map with endpoint details by scanning service source code.
    Use this after the dependency map is built from traces but endpoints are missing.
    Scans each service's GitLab repo for gRPC proto definitions, HTTP controllers,
    and route configs to find the exact endpoints used in service-to-service calls.
    Runs in PARALLEL — fast."""
    from  src.integrations.knowledge_graph.dependency_map import enrich_endpoints_from_source
    return enrich_endpoints_from_source()


@tool
def discover_missing_dependency_map_services() -> str:
    """Discover microservice repos NOT yet in the dependency map and scan their source code.
    The trace-based map only includes services exercised by integration tests.
    This finds additional services from the full GitLab repo list and adds them.
    Use when the map seems incomplete or user asks about services not in the map.
    Runs in PARALLEL — fast."""
    from  src.integrations.knowledge_graph.dependency_map import discover_missing_services
    return discover_missing_services()


@tool
def discover_all_exposed_endpoints() -> str:
    """Discover ALL endpoints each service exposes by scanning source code.
    Use after the dependency map exists to find every gRPC method, HTTP route,
    queue listener, etc. that each service serves — not just the ones hit by tests.
    Runs in PARALLEL — fast."""
    from  src.integrations.knowledge_graph.dependency_map import discover_all_exposed_endpoints as _discover
    return _discover()


@tool
def enrich_dependency_map_from_live_traces(minutes_back: int = 60) -> str:
    """Enrich the dependency map from LIVE production traces in GCP Cloud Trace.

    For each service, searches for recent traces, resolves the full span chain,
    and extracts the exact gRPC methods and HTTP paths used in each call.
    This discovers endpoints that integration tests don't cover.
    Runs in PARALLEL — fast.

    Args:
        minutes_back: How far back to search for traces (default: 60 minutes)
    """
    from  src.integrations.knowledge_graph.dependency_map import enrich_endpoints_from_live_traces
    return enrich_endpoints_from_live_traces(minutes_back=minutes_back)



@tool
def investigate_t0_incident(
    service_name: str,
    minutes: int = 30,
    incident_time: str = "",
    trace_id: str = "",
) -> str:
    """Intelligent incident investigation using T0 detection.

    Automatically:
    1. Expands scope to upstream/downstream dependencies
    2. Fetches broad GCP logs across all related services
    3. Detects T0 — the first abnormal spike
    4. Fetches focused logs in the T0 window
    5. Extracts precursor events before T0
    6. Ranks root-cause candidates by signal weight and dependency position

    Use this as the FIRST tool when a user reports a service is failing,
    returning errors, timing out, or showing elevated latency.

    Args:
        service_name: the reported failing service (e.g. checkout-service)
        minutes: how far back to search for the incident start (default: 30)
        incident_time: ISO 8601 UTC timestamp of when the incident occurred.
                       Use this when the user mentions a past time like
                       "at 10:00 yesterday" or "2 hours ago". Empty string = now.
        trace_id: if provided, trace start time is used as anchor when incident_time is empty.
    """
    from src.incidents.gcp_incident_investigator import format_incident_investigation
    return format_incident_investigation(
        service_name=service_name,
        minutes=minutes,
        incident_time=incident_time,
        trace_id=trace_id,
    )
