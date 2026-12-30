import json
from langgraph.graph import StateGraph, END

from src.state.incident_state import IncidentState

from src.agents.gcp import synthesize_gcp_finding
from src.agents.k8s import synthesize_k8s_finding
from src.agents.code import synthesize_code_finding
from src.agents.knowledge import synthesize_knowledge_finding
from src.graph.nodes.parser_input import parse_input_node
from src.graph.nodes.context_resolver import context_resolver_node
from src.graph.nodes.validate_registry import validate_registry_node
from src.graph.routers.registry_router import registry_router
from src.graph.routers.chat_intent_router import chat_intent_router
from src.graph.nodes.logs_chat import logs_chat_node
from src.graph.nodes.rca_summary import rca_summary_node
from src.graph.nodes.start_investigation import start_investigation_node
from src.graph.nodes.collect_findings import collect_findings_node
from src.graph.nodes.evidence_ranking import evidence_ranking_node
from src.graph.routers.confidence_router import confidence_router
from src.graph.nodes.broaden_investigation import broaden_investigation_node
from src.graph.nodes.evidence_fusion import evidence_fusion_node
from src.graph.nodes.blast_radius import blast_radius_node
from src.graph.nodes.draft_rca import draft_rca_node

from src.graph.nodes.rca_quality_grader import rca_quality_grader_node
from src.graph.routers.rca_grader_router import rca_grader_router
from src.graph.nodes.final_rca import final_rca_node
from src.graph.nodes.escalation_decision import escalation_decision_node
from src.graph.nodes.rank_recommendations import rank_recommendations_node
from src.graph.nodes.build_causal_graph import build_causal_graph_node
from src.graph.nodes.predictive_analysis import predictive_analysis_node

from src.graph.nodes.validate_rca import validate_rca_node
from src.graph.nodes.fix_rca import fix_rca_node
from src.graph.routers.rca_validation_router import rca_validation_router
from src.graph.nodes.reflection_node import reflection_node
from src.graph.routers.reflection_router import reflection_router

from src.graph.nodes.normalize_evidence import normalize_evidence_node
from src.graph.nodes.temporal_evidence import temporal_evidence_node
from src.graph.nodes.trace_analysis import trace_analysis_node
from src.graph.nodes.causal_scoring import causal_scoring_node
from src.graph.routers.evidence_router import evidence_router
from src.graph.nodes.evidence_registry import evidence_registry_node
from src.graph.nodes.historical_learning import historical_learning_node

from src.graph.nodes.t0_root_candidate import t0_root_candidate_node
from src.graph.nodes.timeline_builder import timeline_builder_node
from src.graph.nodes.evidence_confidence_node import evidence_confidence_node

from src.graph.routers.trace_router import trace_router
from src.graph.nodes.trace_investigation import trace_investigation_node

from src.graph.nodes.budget import budget_node
from src.graph.routers.budget_router import budget_router

from src.graph.nodes.direct_answer_node import direct_answer_node
from src.graph.nodes.set_direct_mode import set_direct_mode_node
from src.graph.routers.direct_escalation_router import direct_escalation_router
from src.graph.routers.escalation_approval_router import escalation_approval_router
from src.graph.nodes.escalation_card_node import escalation_card_node
from src.graph.nodes.context_followup_node import context_followup_node
from src.graph.nodes.entity_resolution_node import entity_resolution_node
from src.graph.nodes.entity_validation_node import entity_validation_node
from src.graph.nodes.entity_confirmation_node import entity_confirmation_node
from src.graph.nodes.registry_learning_node import registry_learning_node
from src.graph.nodes.registry_build_node import registry_build_node
from src.graph.routers.entity_confirmation_router import entity_confirmation_router
from src.graph.nodes.k8s_container_resolution_node import k8s_container_resolution_node
from src.graph.nodes.user_memory_load_node import user_memory_load_node
from src.graph.nodes.environment_context_node import environment_context_node
from src.graph.nodes.environment_confirmation_node import environment_confirmation_node
from src.graph.routers.environment_router import environment_router

from langgraph.checkpoint.sqlite import SqliteSaver
import sqlite3

from  src.graph.nodes.investigation_barrier import investigation_barrier_node
from src.graph.routers.investigation_router import investigation_router

from src.agents.k8s.routers import router_after_k8s
from src.graph.utils.node_tracking import already_completed, mark_completed
from src.graph.nodes.prepare_retry import prepare_retry_node

from src.core.config import GCP_PROJECTS
from src.graph.utils.compact_context import compact_context
from src.graph.nodes.gcp_node import gcp_node
from src.graph.nodes.k8s_node import k8s_node
from src.graph.nodes.code_node import code_node
from src.graph.nodes.knowledge_node import knowledge_node
from src.graph.nodes.service_profile_node import service_profile_node
from src.graph.nodes.resolve_components_node import resolve_components_node
from src.graph.nodes.log_prefetch_node import log_prefetch_node

from src.graph.nodes.dependency_pivot_node import dependency_pivot_node
from src.graph.nodes.detect_t0_node import detect_t0_node
from src.graph.nodes.budget_check_node import budget_check_node
from src.graph.routers.early_stop_router import early_stop_router
from src.graph.nodes.investigation_planner_node import investigation_planner_node
from src.graph.nodes.replan_node import replan_node
from src.graph.routers.replan_router import replan_router
from src.graph.nodes.trace_comparison_node import trace_comparison_node
from src.graph.nodes.similar_incidents_node import similar_incidents_node
from src.graph.nodes.save_incident_memory_node import save_incident_memory_node
from src.graph.nodes.review_board_node import review_board_node
from src.graph.nodes.correlation_node import correlation_node
from src.graph.nodes.blast_radius_detector_node import blast_radius_detector_node
from src.graph.nodes.topology_refresh_node import topology_refresh_node
from src.graph.nodes.rabbitmq_node import rabbitmq_node
from src.graph.nodes.pipeline_investigation_node import pipeline_investigation_node


def _direct_domain_router(state: IncidentState) -> str:
    """Route to the agent that set_direct_mode_node classified."""
    return state.get("retry_agent", "knowledge")


def _agent_exit_router(state: IncidentState) -> str:
    """After an agent node, route to direct_answer (direct mode) or investigation_barrier/evidence_fusion (full mode)."""
    # Only route to direct if routing_mode is direct AND we haven't already escalated
    if state.get("routing_mode") == "direct" and not state.get("force_escalation"):
        return "direct"
    return "investigation"


def build_graph():
    builder = StateGraph(IncidentState)
    
    builder.add_node("parse_input",parse_input_node)
    builder.add_node("context_resolver", context_resolver_node)
    builder.add_node("validate_registry", validate_registry_node)
    builder.add_node("logs_chat", logs_chat_node)
    builder.add_node("rca_summary", rca_summary_node)

    builder.add_node("gcp", gcp_node)
    builder.add_node("k8s", k8s_node)
    builder.add_node("code", code_node)
    builder.add_node("knowledge", knowledge_node)
    builder.add_node("service_profile", service_profile_node)
    builder.add_node("investigation_planner", investigation_planner_node)
    builder.add_node("resolve_components", resolve_components_node)
    builder.add_node("log_prefetch", log_prefetch_node)
    builder.add_node("start_investigation", start_investigation_node)
    builder.add_node("collect_findings", collect_findings_node)
    builder.add_node("evidence_ranking", evidence_ranking_node)
    builder.add_node("broaden_investigation", broaden_investigation_node)
    builder.add_node("evidence_fusion", evidence_fusion_node)
    builder.add_node("blast_radius", blast_radius_node)
    builder.add_node("draft_rca", draft_rca_node)

    builder.add_node("rca_quality_grader", rca_quality_grader_node)
    builder.add_node("escalation_decision", escalation_decision_node)
    builder.add_node("rank_recommendations", rank_recommendations_node)
    builder.add_node("final_rca",final_rca_node)

    builder.add_node("t0_root_candidate", t0_root_candidate_node)
    builder.add_node("timeline_builder", timeline_builder_node)

    builder.add_node("trace_investigation", trace_investigation_node)
    builder.add_node("budget", budget_node)

    builder.add_node("investigation_barrier", investigation_barrier_node)
    builder.add_node("prepare_retry", prepare_retry_node)
    builder.add_node("validate_rca", validate_rca_node)
    builder.add_node("fix_rca", fix_rca_node)
    builder.add_node("reflection", reflection_node)
    builder.add_node("normalize_evidence", normalize_evidence_node)
    builder.add_node("trace_analysis", trace_analysis_node)
    builder.add_node("temporal_evidence", temporal_evidence_node)
    builder.add_node("causal_scoring", causal_scoring_node)
    builder.add_node("build_causal_graph", build_causal_graph_node)
    builder.add_node("predictive_analysis", predictive_analysis_node)
    builder.add_node("evidence_registry", evidence_registry_node)
    builder.add_node("historical_learning", historical_learning_node)
    builder.add_node("evidence_confidence", evidence_confidence_node)
    builder.add_node("dependency_pivot", dependency_pivot_node)
    builder.add_node("detect_t0", detect_t0_node)
    builder.add_node("budget_check", budget_check_node)
    builder.add_node("replan", replan_node)
    builder.add_node("trace_comparison", trace_comparison_node)
    builder.add_node("similar_incidents", similar_incidents_node)
    builder.add_node("save_incident_memory", save_incident_memory_node)
    builder.add_node("review_board", review_board_node)
    builder.add_node("correlation", correlation_node)
    builder.add_node("blast_radius_detector", blast_radius_detector_node)
    builder.add_node("topology_refresh", topology_refresh_node)
    builder.add_node("direct_answer", direct_answer_node)
    builder.add_node("escalation_card", escalation_card_node)
    builder.add_node("set_direct_mode", set_direct_mode_node)
    builder.add_node("context_followup", context_followup_node)
    builder.add_node("user_memory_load", user_memory_load_node)
    builder.add_node("environment_resolution", environment_context_node)
    builder.add_node("environment_confirmation", environment_confirmation_node)
    builder.add_node("registry_build", registry_build_node)
    builder.add_node("entity_resolution", entity_resolution_node)
    builder.add_node("entity_validation", entity_validation_node)
    builder.add_node("entity_confirmation", entity_confirmation_node)
    builder.add_node("registry_learning", registry_learning_node)
    builder.add_node("k8s_container_resolution", k8s_container_resolution_node)
    builder.add_node("rabbitmq", rabbitmq_node)
    builder.add_node("pipeline_investigation", pipeline_investigation_node)

    builder.set_entry_point("parse_input")

    builder.add_edge("parse_input", "context_followup")
    builder.add_edge("context_followup", "user_memory_load")
    builder.add_edge("user_memory_load", "environment_resolution")
    builder.add_conditional_edges(
        "environment_resolution",
        environment_router,
        {
            "continue": "registry_build",
            "confirm": "environment_confirmation",
        },
    )
    builder.add_edge("environment_confirmation", END)
    builder.add_edge("registry_build", "entity_resolution")
    builder.add_edge("entity_resolution", "entity_validation")
    builder.add_conditional_edges(
        "entity_validation",
        entity_confirmation_router,
        {
            "continue": "registry_learning",
            "confirm": "entity_confirmation",
            "repo_investigation": "entity_confirmation",
        },
    )
    builder.add_edge("entity_confirmation", END)
    builder.add_edge("registry_learning", "k8s_container_resolution")
    builder.add_edge("k8s_container_resolution", "context_resolver")
    builder.add_conditional_edges(
        "context_resolver",
        chat_intent_router,
        {
            "investigate": "validate_registry",
            "logs": "logs_chat",
            "summary": "rca_summary",
            "recommendations": "final_rca",
            "pipeline_failure": "pipeline_investigation",
            "direct_gcp": "set_direct_mode",
            "direct_k8s": "set_direct_mode",
            "direct_code": "set_direct_mode",
            "direct_knowledge": "set_direct_mode",
        },
    )

    # Direct routing: set_direct_mode → agent → direct_answer → END (or escalate)
    builder.add_conditional_edges(
        "set_direct_mode",
        _direct_domain_router,
        {
            "gcp": "gcp",
            "k8s": "k8s",
            "code": "code",
            "knowledge": "knowledge",
        },
    )
    builder.add_conditional_edges(
        "direct_answer",
        direct_escalation_router,
        {
            "answer": END,
            "escalation_card": "escalation_card",
        },
    )
    builder.add_conditional_edges(
        "escalation_card",
        escalation_approval_router,
        {
            "investigate": "validate_registry",
            "wait": END,
        },
    )

    builder.add_edge("logs_chat", END)
    builder.add_edge("rca_summary", END)
    builder.add_edge("pipeline_investigation", END)

    builder.add_conditional_edges(
        "validate_registry",
        registry_router,
        {
            "ready": "start_investigation",
            "needs_service_confirmation": END,
            "needs_registry_fields": END,
        }
    )
    
    builder.add_conditional_edges(
        "start_investigation",
        trace_router,{
            "trace_investigation":"trace_investigation",
            "normal_investigation":"service_profile",
        }
    )
    builder.add_edge("trace_investigation", "timeline_builder")
    builder.add_edge("service_profile", "topology_refresh")
    builder.add_edge("topology_refresh", "correlation")
    builder.add_edge("correlation", "investigation_planner")
    builder.add_edge("investigation_planner", "resolve_components")
    builder.add_edge("resolve_components", "log_prefetch")
    builder.add_edge("log_prefetch", "t0_root_candidate")

    builder.add_edge("t0_root_candidate", "timeline_builder")
    
    builder.add_edge("timeline_builder", "gcp")
    builder.add_edge("timeline_builder", "k8s")
    builder.add_edge("timeline_builder", "code")
    builder.add_edge("timeline_builder", "rabbitmq")

    builder.add_conditional_edges("gcp", _agent_exit_router, {"investigation": "investigation_barrier", "direct": "direct_answer"})
    builder.add_conditional_edges("k8s", _agent_exit_router, {"investigation": "investigation_barrier", "direct": "direct_answer"})
    builder.add_conditional_edges("code", _agent_exit_router, {"investigation": "investigation_barrier", "direct": "direct_answer"})
    builder.add_conditional_edges("rabbitmq", _agent_exit_router, {"investigation": "investigation_barrier", "direct": "direct_answer"})
    builder.add_conditional_edges("knowledge", _agent_exit_router, {"investigation": "evidence_fusion", "direct": "direct_answer"})
    builder.add_conditional_edges(
        "investigation_barrier",
         investigation_router,
        {
            "collect_findings":"collect_findings",
            "wait":END,
        },
    )

    builder.add_edge("collect_findings", "evidence_ranking")
    builder.add_edge("evidence_ranking", "normalize_evidence")
    builder.add_edge("normalize_evidence", "replan")
    builder.add_conditional_edges(
        "replan",
        replan_router,
        {
            "continue": "detect_t0",
            "finalize": "evidence_fusion",  # still synthesize before escalation
        },
    )
    builder.add_edge("detect_t0", "trace_comparison")
    builder.add_edge("trace_comparison", "dependency_pivot")
    builder.add_edge("dependency_pivot", "review_board")
    builder.add_edge("review_board", "blast_radius_detector")
    builder.add_edge("blast_radius_detector", "budget_check")
    builder.add_conditional_edges(
        "budget_check",
        early_stop_router,
        {
            "continue":  "trace_analysis",
            "finalize":  "escalation_decision",
        },
    )
    builder.add_edge("trace_analysis", "temporal_evidence")
    builder.add_edge("temporal_evidence", "causal_scoring")
    builder.add_edge("causal_scoring", "build_causal_graph")
    builder.add_edge("build_causal_graph", "predictive_analysis")
    builder.add_edge("predictive_analysis", "evidence_registry")
    builder.add_conditional_edges(
        "evidence_registry",
        evidence_router,
        {
            "continue": "knowledge",
            "needs_more_data": "broaden_investigation",
        },
    )
    builder.add_edge("broaden_investigation", "knowledge")

    builder.add_edge("evidence_fusion", "evidence_confidence")
    builder.add_edge("evidence_confidence", "blast_radius")
    builder.add_edge("blast_radius", "draft_rca")
    builder.add_edge("draft_rca", "reflection")
    builder.add_conditional_edges(
        "reflection",
        reflection_router,
        {
            "pass": "validate_rca",
            "fix": "fix_rca",
        },
    )
    builder.add_edge("fix_rca", "reflection")
    builder.add_conditional_edges(
        "validate_rca",
        rca_validation_router,
        {
            "valid": "rca_quality_grader",
            "fix_rca": "fix_rca",
        },
    )
    builder.add_conditional_edges(
        "rca_quality_grader",
        rca_grader_router,
        {
            "finalize": "escalation_decision",
            "needs_more_evidence": "budget",
        }
    )
    builder.add_edge("budget", "prepare_retry")
    builder.add_conditional_edges(
        "prepare_retry",
        budget_router,
        {
           "retry_gcp":"gcp",
           "retry_k8s":"k8s",
           "retry_code":"code",
           "retry_rabbitmq":"rabbitmq",
           "retry_knowledge":"knowledge",
           "finalize":"escalation_decision",
        }
    )

    builder.add_edge("escalation_decision", "rank_recommendations")
    builder.add_edge("rank_recommendations", "final_rca")
    builder.add_edge("final_rca", "historical_learning")
    builder.add_edge("historical_learning", "save_incident_memory")
    builder.add_edge("save_incident_memory", END)
     
    
    conn = sqlite3.connect("cache/checkpoints/incident_graph.sqlite", check_same_thread=False)
    memory = SqliteSaver(conn)

    return builder.compile(checkpointer=memory)
