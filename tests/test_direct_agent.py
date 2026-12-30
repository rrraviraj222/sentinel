"""
Tests for Production Step 8 — direct-agent response flow.

Covers:
- format_direct_answer() output contract for all 4 domains
- K8S_ONLY: sections (current_state, restarts_events, log_summary, risk, next_checks)
- GCP_ONLY: sections (trace_log_metric, error_pattern, latency_status, affected_service, next_checks)
- CODE_ONLY: sections (recent_changes, risky_area, why_it_matters, refs, next_checks)
- KNOWLEDGE_ONLY: sections (topology_answer, related_services, known_flow, sources, next_checks)
- Markdown output has required structure
- called_agents contains only the requested domain
- direct_agent_graph: build succeeds, nodes are correct
- Routing guarantee: K8S_ONLY/GCP_ONLY/CODE_ONLY/KNOWLEDGE_ONLY → direct_agent, not investigate
- FULL_INCIDENT → investigate, not direct_agent
"""
import pytest
from src.agents.response.direct_answer import format_direct_answer
from src.schemas.agent_finding import AgentFinding, EvidenceItem


# ── Helpers ───────────────────────────────────────────────────────────────────

def _finding(agent: str, issue: str = "test issue", signal: str = "oom",
             sev: str = "critical", summary: str = "test signal",
             rc: str = "root cause", conf: str = "high",
             limitations: list = None) -> dict:
    ev = EvidenceItem(source=agent, signal_type=signal, severity=sev,
                      summary=summary, service="test-svc", raw_ref=f"{agent}/ref-1")
    return AgentFinding(
        agent=agent, issue=issue, evidence=[ev],
        suspected_root_cause=rc, confidence=conf,
        limitations=limitations or [],
    ).model_dump()


# ── Output contract ───────────────────────────────────────────────────────────

class TestDirectAnswerContract:
    def test_all_required_fields_present(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="svc-a")
        for field in ("domain", "service", "answer", "sections", "confidence",
                      "called_agents", "markdown", "next_checks"):
            assert field in result, f"missing: {field}"

    def test_called_agents_contains_only_domain(self):
        for domain in ("k8s", "gcp", "code", "knowledge"):
            result = format_direct_answer(domain, _finding(domain), service="svc")
            assert result["called_agents"] == [domain]

    def test_confidence_from_finding(self):
        result = format_direct_answer("k8s", _finding("k8s", conf="medium"), service="svc")
        assert result["confidence"] == "medium"

    def test_domain_set_correctly(self):
        for domain in ("k8s", "gcp", "code", "knowledge"):
            result = format_direct_answer(domain, _finding(domain), service="svc")
            assert result["domain"] == domain

    def test_service_set_correctly(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="catalog-api")
        assert result["service"] == "catalog-api"

    def test_answer_is_non_empty_string(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="svc")
        assert isinstance(result["answer"], str)
        assert len(result["answer"]) > 0

    def test_next_checks_is_list(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="svc")
        assert isinstance(result["next_checks"], list)
        assert len(result["next_checks"]) > 0

    def test_empty_finding_does_not_crash(self):
        result = format_direct_answer("k8s", {}, service="svc")
        assert "answer" in result
        assert "markdown" in result


# ── K8S_ONLY sections ─────────────────────────────────────────────────────────

class TestK8SSections:
    def test_has_all_k8s_sections(self):
        result = format_direct_answer("k8s", _finding("k8s", signal="oom"), service="svc")
        sections = result["sections"]
        for key in ("current_state", "restarts_events", "log_summary", "risk", "next_checks"):
            assert key in sections, f"missing k8s section: {key}"

    def test_current_state_from_issue(self):
        result = format_direct_answer("k8s", _finding("k8s", issue="pod OOMKilled"), service="svc")
        assert "OOMKilled" in result["sections"]["current_state"]

    def test_oom_signal_in_restarts_events(self):
        result = format_direct_answer("k8s", _finding("k8s", signal="oom", summary="OOMKilled exit 137"), service="svc")
        assert "OOMKilled" in result["sections"]["restarts_events"] or "OOMKilled" in result["answer"]

    def test_risk_from_suspected_root_cause(self):
        result = format_direct_answer("k8s", _finding("k8s", rc="memory limit exceeded"), service="svc")
        assert "memory" in result["sections"]["risk"].lower()

    def test_next_checks_has_kubectl_command(self):
        result = format_direct_answer("k8s", _finding("k8s", signal="oom"), service="svc")
        checks = result["next_checks"]
        assert any("kubectl" in c.lower() for c in checks)

    def test_markdown_contains_kubernetes_header(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="svc")
        assert "Kubernetes" in result["markdown"]


# ── GCP_ONLY sections ─────────────────────────────────────────────────────────

class TestGCPSections:
    def test_has_all_gcp_sections(self):
        result = format_direct_answer("gcp", _finding("gcp", signal="error_log"), service="svc")
        sections = result["sections"]
        for key in ("trace_log_metric", "error_pattern", "latency_status", "affected_service", "next_checks"):
            assert key in sections, f"missing gcp section: {key}"

    def test_error_pattern_from_evidence(self):
        result = format_direct_answer("gcp", _finding("gcp", signal="error_log", summary="500 errors spike"), service="svc")
        assert "500" in result["sections"]["error_pattern"] or "500" in result["answer"]

    def test_affected_service_from_called_service(self):
        finding = _finding("gcp")
        finding["called_service"] = "upstream-svc"
        result = format_direct_answer("gcp", finding, service="svc")
        assert result["sections"]["affected_service"] == "upstream-svc"

    def test_next_checks_mentions_gcp_logging(self):
        result = format_direct_answer("gcp", _finding("gcp"), service="svc")
        checks = result["next_checks"]
        assert any("gcp" in c.lower() or "logging" in c.lower() or "cloud" in c.lower() for c in checks)

    def test_markdown_contains_gcp_header(self):
        result = format_direct_answer("gcp", _finding("gcp"), service="svc")
        assert "GCP" in result["markdown"]


# ── CODE_ONLY sections ────────────────────────────────────────────────────────

class TestCodeSections:
    def test_has_all_code_sections(self):
        result = format_direct_answer("code", _finding("code", signal="deployment"), service="svc")
        sections = result["sections"]
        for key in ("recent_changes", "risky_area", "why_it_matters", "refs", "next_checks"):
            assert key in sections, f"missing code section: {key}"

    def test_recent_changes_from_evidence(self):
        result = format_direct_answer("code", _finding("code", signal="deployment", summary="memory limit removed in MR #42"), service="svc")
        assert "memory" in result["sections"]["recent_changes"].lower() or "memory" in result["answer"].lower()

    def test_refs_from_raw_ref(self):
        finding = _finding("code", signal="deployment")
        finding["evidence"][0]["raw_ref"] = "mr/42"
        result = format_direct_answer("code", finding, service="svc")
        assert "mr/42" in result["sections"]["refs"]

    def test_next_checks_mentions_mr(self):
        result = format_direct_answer("code", _finding("code"), service="svc")
        checks = result["next_checks"]
        assert any("mr" in c.lower() or "commit" in c.lower() or "git" in c.lower() for c in checks)

    def test_markdown_contains_gitlab_header(self):
        result = format_direct_answer("code", _finding("code"), service="svc")
        assert "GitLab" in result["markdown"] or "Code" in result["markdown"]


# ── KNOWLEDGE_ONLY sections ───────────────────────────────────────────────────

class TestKnowledgeSections:
    def test_has_all_knowledge_sections(self):
        result = format_direct_answer("knowledge", _finding("knowledge", signal="dependency"), service="svc")
        sections = result["sections"]
        for key in ("topology_answer", "related_services", "known_flow", "sources", "next_checks"):
            assert key in sections, f"missing knowledge section: {key}"

    def test_topology_answer_from_issue(self):
        result = format_direct_answer("knowledge", _finding("knowledge", issue="catalog-api is upstream"), service="svc")
        assert "catalog-api" in result["sections"]["topology_answer"]

    def test_related_services_from_evidence(self):
        finding = _finding("knowledge", signal="dependency")
        finding["evidence"][0]["service"] = "upstream-svc"
        result = format_direct_answer("knowledge", finding, service="svc")
        assert "upstream-svc" in result["sections"]["related_services"]

    def test_next_checks_mentions_dependency(self):
        result = format_direct_answer("knowledge", _finding("knowledge"), service="svc")
        checks = result["next_checks"]
        assert any("dependency" in c.lower() or "upstream" in c.lower() or "runbook" in c.lower() for c in checks)

    def test_markdown_contains_knowledge_header(self):
        result = format_direct_answer("knowledge", _finding("knowledge"), service="svc")
        assert "Knowledge" in result["markdown"]


# ── Markdown structure ────────────────────────────────────────────────────────

class TestMarkdownStructure:
    def test_markdown_has_answer_section(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="svc")
        assert "### Answer" in result["markdown"]

    def test_markdown_has_next_checks_section(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="svc")
        assert "### Next Checks" in result["markdown"]

    def test_markdown_has_confidence(self):
        result = format_direct_answer("k8s", _finding("k8s", conf="high"), service="svc")
        assert "high" in result["markdown"].lower()

    def test_markdown_has_limitations_when_present(self):
        result = format_direct_answer("k8s", _finding("k8s", limitations=["no previous logs"]), service="svc")
        assert "Limitations" in result["markdown"]
        assert "no previous logs" in result["markdown"]

    def test_markdown_has_generated_footer(self):
        result = format_direct_answer("k8s", _finding("k8s"), service="svc")
        assert "Generated:" in result["markdown"]
        assert "direct" in result["markdown"]


# ── direct_agent_graph ────────────────────────────────────────────────────────

class TestDirectAgentGraph:
    def test_graph_builds_without_error(self):
        from src.graph.builders.direct_agent_graph import build_direct_agent_graph
        graph = build_direct_agent_graph()
        assert graph is not None

    def test_graph_has_run_agent_node(self):
        from src.graph.builders.direct_agent_graph import build_direct_agent_graph
        graph = build_direct_agent_graph()
        # LangGraph compiled graph has get_graph() method
        nodes = graph.get_graph().nodes
        assert "run_agent" in nodes

    def test_graph_has_format_answer_node(self):
        from src.graph.builders.direct_agent_graph import build_direct_agent_graph
        graph = build_direct_agent_graph()
        nodes = graph.get_graph().nodes
        assert "format_answer" in nodes


# ── Routing guarantee ─────────────────────────────────────────────────────────

class TestRoutingGuarantee:
    """
    Verify that direct modes route to direct_agent (not investigate),
    and FULL_INCIDENT routes to investigate (not direct_agent).
    """

    def test_k8s_only_routes_to_direct_agent(self):
        from src.graph.routers.intent_router import route_intent, ROUTE_K8S_ONLY
        state = {"raw_input": "show pods in production"}
        route = route_intent(state)
        assert route == ROUTE_K8S_ONLY

    def test_gcp_only_routes_to_direct_agent(self):
        from src.graph.routers.intent_router import route_intent, ROUTE_GCP_ONLY
        state = {"raw_input": "search trace id abc123"}
        route = route_intent(state)
        assert route == ROUTE_GCP_ONLY

    def test_code_only_routes_to_direct_agent(self):
        from src.graph.routers.intent_router import route_intent, ROUTE_CODE_ONLY
        state = {"raw_input": "check recent MR for inventory-api"}
        route = route_intent(state)
        assert route == ROUTE_CODE_ONLY

    def test_knowledge_only_routes_to_direct_agent(self):
        from src.graph.routers.intent_router import route_intent, ROUTE_KNOWLEDGE_ONLY
        state = {"raw_input": "show dependency map for catalog-api"}
        route = route_intent(state)
        assert route == ROUTE_KNOWLEDGE_ONLY

    def test_full_incident_routes_to_investigate(self):
        from src.graph.routers.intent_router import route_intent, ROUTE_FULL_INCIDENT
        state = {"raw_input": "why is schedulering-service failing?"}
        route = route_intent(state)
        assert route == ROUTE_FULL_INCIDENT

    def test_direct_modes_not_full_incident(self):
        """Direct mode queries must NOT return FULL_INCIDENT route."""
        from src.graph.routers.intent_router import route_intent, ROUTE_FULL_INCIDENT
        direct_queries = [
            "show pods in production",
            "search trace id abc123",
            "check recent MR for inventory-api",
            "show dependency map for catalog-api",
        ]
        for query in direct_queries:
            route = route_intent({"raw_input": query})
            assert route != ROUTE_FULL_INCIDENT, f"'{query}' should not route to FULL_INCIDENT, got {route}"

    def test_rca_query_not_direct(self):
        """RCA queries must NOT return a direct mode route."""
        from src.graph.routers.intent_router import route_intent, ROUTE_FULL_INCIDENT
        rca_queries = [
            "why is inventory-api failing?",
            "what caused the outage?",
            "run RCA for catalog-api",
        ]
        for query in rca_queries:
            route = route_intent({"raw_input": query})
            assert route == ROUTE_FULL_INCIDENT, f"'{query}' should route to FULL_INCIDENT, got {route}"
