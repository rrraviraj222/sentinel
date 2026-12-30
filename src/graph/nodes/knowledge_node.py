import json

from src.agents.knowledge import synthesize_knowledge_finding
from src.common.errors import safe_node
from src.graph.intelligence.evidence_compressor import compress_evidence_for_llm
from src.graph.utils.compact_context import compact_context
from src.graph.utils.heuristic_patterns import detect_heuristic_signals
from src.graph.utils.knowledge_tools import collect_knowledge_evidence
from src.graph.utils.node_tracking import already_completed, mark_completed
from src.state.incident_state import IncidentState

_MAX_EVIDENCE_CHARS = 12_000  # keep well under Bedrock token limits


def _truncate(obj, max_chars: int = 2000) -> str:
    """Serialize and truncate a dict/list to avoid token bloat."""
    try:
        s = json.dumps(obj, default=str)
        return s[:max_chars] + ("..." if len(s) > max_chars else "")
    except Exception:
        return str(obj)[:max_chars]


@safe_node("knowledge", fallback={"knowledge_findings": {}})
def knowledge_node(state: IncidentState) -> dict:
    if already_completed(state, "knowledge"):
        return {}

    # Skip knowledge agent during investigation pipeline if disabled
    # Still runs for direct knowledge queries (routing_mode == "direct")
    from src.core.config import KNOWLEDGE_AGENT_ENABLED
    if not KNOWLEDGE_AGENT_ENABLED and state.get("routing_mode") != "direct":
        return {"knowledge_findings": {"skipped": True, "reason": "KNOWLEDGE_AGENT_ENABLED=false (investigation mode)"}}

    parsed = state.get("parsed_input", {}) or {}

    service = (
        parsed.get("service_name")
        or state.get("service_name")
        or "unknown"
    )

    namespace = (
        state.get("resolved_namespace")
        or parsed.get("namespace")
        or state.get("namespace")
        or ""
    )

    symptoms = (
        parsed.get("symptoms")
        or state.get("symptoms")
        or []
    )

    if isinstance(symptoms, str):
        symptoms = [symptoms]

    incident_services = [service] if service and service != "unknown" else []

    errors = []

    # --------------------------------------------------------
    # KNOWLEDGE GRAPH TOOL CALLS
    # --------------------------------------------------------

    kg_results = collect_knowledge_evidence(
        service=service,
        incident_services=incident_services,
        symptoms=symptoms,
        errors=errors,
    )

    # --------------------------------------------------------
    # BUILD EVIDENCE
    # --------------------------------------------------------

    evidence = {
        "service": service,
        "namespace": namespace,
        "symptoms": symptoms,
        "timeline": (state.get("timeline", []) or [])[:5],
        "ranked_evidence": (state.get("ranked_evidence", []) or [])[:5],
        "gcp_summary": _truncate(state.get("gcp_findings", {}) or {}),
        "k8s_summary": _truncate(state.get("k8s_findings", {}) or {}),
        "code_summary": _truncate(state.get("code_findings", {}) or {}),
        "t0_context": _truncate(state.get("t0_context", {}) or {}),
        **kg_results,
        "dependency_hints": [],
        "blast_radius_hints": [],
        "known_risk_patterns": [],
        "errors": errors,
    }

    # --------------------------------------------------------
    # HEURISTIC FALLBACK
    # --------------------------------------------------------

    text_blob = json.dumps(evidence, default=str).lower()
    hints = detect_heuristic_signals(text_blob)

    evidence["dependency_hints"] = hints["dependency_hints"]
    evidence["blast_radius_hints"] = hints["blast_radius_hints"]
    evidence["known_risk_patterns"] = hints["known_risk_patterns"]

    # --------------------------------------------------------
    # PRIORITY COMPRESSION
    # --------------------------------------------------------

    compression = compress_evidence_for_llm(state, max_chars=_MAX_EVIDENCE_CHARS)
    compressed = compression["compressed_data"] if compression["kept_count"] > 0 else {}
    evidence["timeline"] = compressed.get("timeline", evidence["timeline"])
    evidence["ranked_evidence"] = compressed.get("ranked_evidence", evidence["ranked_evidence"])

    # --------------------------------------------------------
    # SYNTHESIZE
    # --------------------------------------------------------

    tool_evidence_str = json.dumps(evidence, default=str)
    if len(tool_evidence_str) > _MAX_EVIDENCE_CHARS:
        tool_evidence_str = tool_evidence_str[:_MAX_EVIDENCE_CHARS] + "...[truncated]"

    result = synthesize_knowledge_finding(
        task=(
            f"Analyze real service topology, dependency graph, blast radius, "
            f"causal chain, T0 investigation, historical incidents, and mitigation "
            f"guidance for service={service}, namespace={namespace}. "
            "Use GCP, Kubernetes, Code, and Knowledge Graph evidence together. "
            "Do not invent dependencies. Prefer actual dependency-map evidence over keyword hints. "
            "If dependency graph data is missing or empty, clearly state topology confidence is low. "
            "Explain upstream/downstream risk, propagation path, probable causal chain, "
            "and operational recommendations."
        ),
        context=compact_context(state),
        tool_evidence=tool_evidence_str,
    )

    knowledge_result = (
        result.model_dump()
        if hasattr(result, "model_dump")
        else result
    )

    return {
        "knowledge_findings": knowledge_result,
        "raw_knowledge_evidence": evidence,
        "completed_nodes": mark_completed(state, "knowledge"),
    }
