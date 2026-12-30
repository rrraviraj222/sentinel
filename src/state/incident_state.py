from typing import Any, TypedDict, Annotated
from src.core.time_window import IncidentWindow


def last_value(existing, new):
    return new


def merged_complted_lists(existing: list[str], new: list[str]) -> list[str]:
    result = []
    for source in [existing or [] , new or []]:
        for item in source:
            if isinstance(item,list):
                for sub in item:
                    if sub not in result:
                        result.append(sub)
            else:
                if item not in result:
                    result.append(item)
    return result


class IncidentState(TypedDict, total=False):
    raw_input: str
    message: list[Any]
    incident_window: IncidentWindow

    parsed_input: dict

    namespace: str
    service_name: str
    trace_id: list[str]
    symptoms: list[str]
    request_type: str

    k8s_findings: dict
    gcp_findings: dict
    code_findings: dict
    knowledge_findings: dict

    evidence_items: list[dict]
    ranked_evidence: list[dict]
    fused_evidence: list[dict]

    raw_gcp_evidence: dict
    raw_k8s_evidence: dict
    raw_knowledge_evidence: dict

    log_cache: dict  # BigQuery prefetched logs (shared by gcp_node + t0 detector)

    t0_context: dict
    timeline: list[dict]
    blast_radius: dict

    agent_called: list[str]
    investigation_rounds: int
    investigation_budget: dict

    confidence: str
    final_answer: str
    rca_report: dict
    rca_grade: dict
    rca_template: str
    has_errors: bool

    service_candidates: list[str]
    missing_registry_fields: dict
    wrong_name_suspects: list[list]
    unresolved_service: str
    retry_agent: str

    investigation_id: str
    investigation_started_at: str
    force_escalation: bool

    trace_investigation: dict
    trace_findings: list[dict]
    trace_rankings: list[dict]
    # enriched_trace: Merged Cloud Trace spans + BQ logs for instant follow-up queries.
    # SHARED STATE — written by BOTH:
    #   1. trace_investigation_node (incident_graph path — full investigation)
    #   2. direct_agent_graph: fetch_trace() + _run_subagent_node() (direct agent path)
    # READ by: context_followup_node → lookup_enriched_trace()
    # Contains: trace_id, trace_start/end, services_involved[], call_chain[],
    #           findings (errors/slow_spans/time_gaps), bq_logs_by_service{}, name_map{}
    enriched_trace: dict
    runtime_trace_edges: list[dict]
    earliest_trace_failures: dict
    dependency_lookup: dict
    runtime_dependency_graph: dict
    critical_path: list[dict]
    latency_hotspots: list[dict]
    failure_propagation: list[dict]
    dependency_risk_scores: list[dict]
    bottleneck_services: list[dict]
    cascading_failure_paths: list[dict]
    critical_services: list[dict]
    blast_amplifiers: list[dict]
    probable_root_cause: str

    completed_investigations: list[str]
    completed_nodes: Annotated[list[str], merged_complted_lists]
    retry_node: str | None
    fix_rca_attempts: int
    retry_history: list[str]
    rca_validation: Annotated[dict, last_value]
    normalized_evidence: list[dict]
    evidence_by_service: dict
    evidence_timeline: list[dict]
    causal_evidence: list[dict]
    evidence_registry: dict
    final_markdown: str
    similar_incidents: list[dict]
    semantic_incidents: list[dict]
    ranked_recommendations: list[dict]
    causal_graph_edges: list[dict]
    predicted_failures: list[dict]
    deployment_risk: dict
    chat_history: list

    routing_mode: str
    target_domain: str
    direct_question: str
    direct_answer: str
    direct_answer_sources: list[dict]
    direct_escalation_required: bool
    direct_escalation_reason: str

    # Entity resolution fields
    canonical_service_name: str
    resolved_k8s_name: str
    resolved_gcp_names: list[str]
    resolved_gitlab_name: str
    resolved_namespace: str
    entity_resolution_confidence: float
    entity_resolution_status: str
    entity_candidates: list[dict]
    entity_confirmation_required: bool
    user_selected_entity: dict
    entity_resolution_reason: str
    original_user_service_input: str

    # Environment resolution fields
    environment_context: dict
    user_id: str
    user_email: str
    user_memory_loaded: bool
    user_default_region: str
    user_default_cluster: str
    user_default_namespace: str
    user_last_environment: dict
    user_service_aliases: dict
    resolved_region: str
    resolved_cluster: str
    resolved_environment_status: str
    environment_resolution_source: str
    environment_confirmation_required: bool
    available_regions: list[str]
    available_clusters: list[str]
    available_namespaces: list[str]
    environment_resolution_reason: str

    active_incident_id: str
    active_service: str
    active_namespace: str
    active_time_range: dict
    previous_route: str
    previous_domain: str
    conversation_context: dict

    # --------------------------------------------------------
    # HISTORICAL LEARNING FIELDS
    # --------------------------------------------------------
    historical_matches: list[dict]
    incident_fingerprint: str

    # --------------------------------------------------------
    # BAYESIAN / INTELLIGENCE FIELDS
    # --------------------------------------------------------
    bayesian_scores: dict
    runtime_dependency_graph: dict
    dependency_risk_scores: list[dict]
    remediation_plan: dict
    reflection_feedback: dict
    rca_quality_score: int
    weak_claims: list[str]
    probabilistic_scores: list[dict]
    root_cause_confidence: dict
    uncertainty_score: float
    propagation_scores: dict
    bottleneck_services: list[dict]
    cascading_failure_paths: list[dict]
    critical_services: list[dict]
    blast_amplifiers: list[dict]
    timeline_markdown: str
    timeline_confidence: dict
    incident_timeline: list[dict]

    weighted_confidence_score: float
    confidence_breakdown: dict
    first_failure_event: dict
    cascading_sequence: list[dict]
    escalation_points: list[dict]

    # --------------------------------------------------------
    # ESCALATION FIELDS
    # --------------------------------------------------------
    escalation_recommended: bool
    escalation_reason: list[str]
    escalation_confidence: str  # low | medium | high
    escalation_state: str       # NO_ESCALATION | INVESTIGATE_RECOMMENDED | AUTO_ESCALATED
    user_approved_investigation: bool
    escalation_card_shown: bool

    # --------------------------------------------------------
    # K8S CONTAINER RESOLUTION FIELDS
    # --------------------------------------------------------
    resolved_k8s_container: str
    available_k8s_containers: list[str]
    container_resolution_status: str  # resolved, missing, user_confirmed

    # --------------------------------------------------------
    # CHAT MEMORY FIELDS
    # --------------------------------------------------------
    logs: list
    recommendations: list
    last_user_message: str
    last_assistant_message: str

    # --------------------------------------------------------
    # OBSERVABILITY MODEL FIELDS
    # --------------------------------------------------------
    metrics: dict
    trace_data: list[dict]
    timeline_events: list[dict]
    dependency_chain: list[str]
    runtime_graph: dict

    # --------------------------------------------------------
    # P0 HARDENING FIELDS
    # --------------------------------------------------------
    broaden_attempts: int
    investigation_window_expanded: bool
    broaden_reason: str
    entity_resolution_status: str
    entity_resolution_confidence: float
    service_candidates: list[str]

    # --------------------------------------------------------
    # INTENT ROUTER FIELDS
    # --------------------------------------------------------
    time_range: str
    deployment_id: str
    needs_clarification: bool
    clarification_reason: str
    investigation_mode: str  # inventory | metrics_query | metrics_discovery | incident_rca | escalation_analysis

    # --------------------------------------------------------
    # INTERNAL ROUTER FIELDS (set by chat_intent_router)
    # --------------------------------------------------------
    router_classified_intent: str
    router_classified_domain: str
    requires_live_service: bool
    _pre_route_result: str  # cached route from _pre_route_node for _chat_router
    _env_confirmed: dict
    _confirmed_raw_input: str

    # --------------------------------------------------------
    # REPO / URL FIELDS
    # --------------------------------------------------------
    repo_url: str
    repo_slug: str
    service_resolution_source: str   # registry | alias | repo_url | conversation | user_confirmation
    unresolved_service_allowed: bool

    # --------------------------------------------------------
    # FAILURE INTELLIGENCE FIELDS
    # --------------------------------------------------------
    failure_chain: dict
    service_criticality_profile: dict
    service_profiles: dict           # keyed by service name, repo-derived profiles
    conversation_transition: str
    transition_confidence: float
    transition_reason: str
    active_investigation_context: dict
    previous_investigation_context: dict
    evidence_coverage: dict   # coverage_score, missing_sources, queried_aliases, warnings

    # --------------------------------------------------------
    # TIME WINDOW FIELDS
    # --------------------------------------------------------
    user_requested_window: dict
    effective_search_window: dict
    t0_window: dict
    time_window: dict   # canonical unified time window — all agents read this

    # --------------------------------------------------------
    # SERVICE CONTEXT FIELDS
    # --------------------------------------------------------
    service_contexts: dict   # per-service namespace/repo context

    # --------------------------------------------------------
    # COMPONENT RESOLUTION FIELDS
    # --------------------------------------------------------
    component_resolution: dict   # set by resolve_components_node, read by gcp/k8s/code agents

    # --------------------------------------------------------
    # DEPENDENCY PIVOT FIELDS
    # --------------------------------------------------------
    dependency_pivot_service: str   # root_service (backward compat)
    dependency_causal_chain: list[dict]  # ordered chain: reported → root
    dependency_pivot_result: dict   # full output of intelligence/dependency/pivot.py

    # --------------------------------------------------------
    # T0 CANDIDATE FIELDS (intelligence layer)
    # --------------------------------------------------------
    t0_candidate: dict   # output of intelligence/t0/detector.py

    # --------------------------------------------------------
    # BUDGET FIELDS
    # --------------------------------------------------------
    budget_stop_early:  bool   # set by budget_check_node
    budget_stop_reason: str    # human-readable stop reason

    # --------------------------------------------------------
    # FINAL RCA FIELDS
    # --------------------------------------------------------
    final_rca: dict   # FinalRCA dict from generator.py

    # --------------------------------------------------------
    # OBSERVABILITY FIELDS
    # --------------------------------------------------------
    run_id: str   # unique ID for this graph run, attached to all observability records

    # --------------------------------------------------------
    # INVESTIGATION PLAN FIELDS
    # --------------------------------------------------------
    investigation_plan: dict   # output of investigation_planner.plan()
    replan_result: dict        # output of replanner.replan()

    # --------------------------------------------------------
    # SERVICE INTELLIGENCE FIELDS
    # --------------------------------------------------------
    service_intelligence: dict   # ServiceProfile.to_dict() for the reported service

    # --------------------------------------------------------
    # CONFIDENCE ENGINE FIELDS
    # --------------------------------------------------------
    confidence_result: dict   # output of confidence_engine.calculate()

    # --------------------------------------------------------
    # TRACE COMPARISON FIELDS
    # --------------------------------------------------------
    trace_comparison: dict   # output of trace_comparator.compare()

    # --------------------------------------------------------
    # INCIDENT MEMORY FIELDS
    # --------------------------------------------------------
    similar_incidents:        list[dict]   # top similar past incidents
    similar_incidents_result: dict         # full result with metadata
    saved_incident_memory:    dict         # the record saved after RCA

    # --------------------------------------------------------
    # RUNBOOK + HANDOFF FIELDS
    # --------------------------------------------------------
    runbook: dict   # output of runbook_generator.generate_runbook()

    # --------------------------------------------------------
    # REVIEW BOARD FIELDS
    # --------------------------------------------------------
    review_board_result: dict   # output of review_board.consensus.run_review_board()

    # --------------------------------------------------------
    # EVENT STREAM FIELDS
    # --------------------------------------------------------
    stream_events: list[dict]   # snapshot of InvestigationEvent dicts for this run

    # --------------------------------------------------------
    # CORRELATION FIELDS
    # --------------------------------------------------------
    correlation_result: dict        # output of incident_correlator.correlate()
    alert_clusters:     list[dict]  # output of alert_clusterer.cluster_alerts()
    active_alerts:      list[dict]  # active alerts passed in by the caller

    # --------------------------------------------------------
    # BLAST RADIUS FIELDS
    # --------------------------------------------------------
    blast_radius_result: dict   # output of intelligence/blast_radius/detector.py

    # --------------------------------------------------------
    # TOPOLOGY FIELDS
    # --------------------------------------------------------
    topology_result: dict   # output of topology_builder.build_topology_from_state()
    dependency_map:  dict   # standard {"edges": [...]} format — updated by topology_refresh

    # --------------------------------------------------------
    # DIRECT AGENT GRAPH INTERNAL FIELDS
    # --------------------------------------------------------
    _query_classification: dict
    _code_context: dict
    _gcp_context: dict
    _simple_fetch_empty: bool
    _needed_domain: str
    _first_agent_answer: str
    _second_agent_answer: str
    _all_tools_called: list[str]
    _agent_answers: list[dict]
    _review_verdict: str
    _next_agent_domain: str
    _next_agent_reason: str
    _next_agent_same_domain: bool

    # --------------------------------------------------------
    # RABBITMQ FIELDS
    # --------------------------------------------------------
    rabbitmq_evidence: list[dict]   # output of intelligence/rabbitmq/analyzer.py

    # --------------------------------------------------------
    # CODE DIFF ANALYSIS FIELDS
    # --------------------------------------------------------
    code_diff_analysis: dict   # output of intelligence/code_diff/analyzer.py

    # --------------------------------------------------------
    # ESTABLISHED FACTS FIELDS (cross-prompt consistency)
    # --------------------------------------------------------
    established_facts: list[dict]   # locked facts from prior investigations

    # --------------------------------------------------------
    # REMEDIATION FIELDS
    # --------------------------------------------------------
    remediation_result: dict   # output of remediation/recommender.recommend()

    # --------------------------------------------------------
    # PIPELINE INVESTIGATION FIELDS
    # --------------------------------------------------------
    pipeline_id: str              # GitLab pipeline ID
    pipeline_project: str         # GitLab project path
    pipeline_url: str             # Full pipeline URL
    pipeline_report: dict         # PipelineFailureReport.model_dump()
