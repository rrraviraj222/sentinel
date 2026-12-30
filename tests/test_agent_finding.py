"""
Tests for Production Step 2 — standard AgentFinding schema.

Covers:
- AgentFinding schema validation
- EvidenceItem schema validation
- Backward-compat aliases (K8sFinding, GCPFinding, CodeFinding, KnowledgeFinding)
- collect_findings_node reads standardized fields
- evidence_ranking_node ranks by confidence + severity
- No raw data fields on AgentFinding
"""
import pytest
from src.schemas.agent_finding import AgentFinding, EvidenceItem


# ── EvidenceItem ──────────────────────────────────────────────────────────────

class TestEvidenceItem:
    def test_required_fields(self):
        ev = EvidenceItem(source="k8s", summary="pod restarted")
        assert ev.source == "k8s"
        assert ev.summary == "pod restarted"
        assert ev.signal_type == "unknown"
        assert ev.severity == "info"
        assert ev.confidence == 0.5

    def test_all_fields(self):
        ev = EvidenceItem(
            timestamp="2026-05-29T10:12:00Z",
            source="k8s",
            service="catalog-api",
            namespace="production",
            severity="critical",
            signal_type="oom",
            summary="Pod catalog-api-xxx restarted with exit code 137 / OOMKilled",
            raw_ref="pod/catalog-api-xxx",
            confidence=0.95,
        )
        assert ev.severity == "critical"
        assert ev.signal_type == "oom"
        assert ev.namespace == "production"
        assert ev.raw_ref == "pod/catalog-api-xxx"
        assert ev.confidence == 0.95

    def test_valid_signal_types(self):
        for sig in ("restart", "oom", "latency", "error_log", "deployment", "trace", "dependency", "config", "unknown"):
            ev = EvidenceItem(source="gcp", summary="test", signal_type=sig)
            assert ev.signal_type == sig

    def test_valid_severities(self):
        for sev in ("info", "warning", "error", "critical"):
            ev = EvidenceItem(source="k8s", summary="test", severity=sev)
            assert ev.severity == sev

    def test_invalid_source_rejected(self):
        with pytest.raises(Exception):
            EvidenceItem(source="prometheus", summary="test")

    def test_invalid_signal_type_rejected(self):
        with pytest.raises(Exception):
            EvidenceItem(source="k8s", summary="test", signal_type="crash")

    def test_confidence_bounds(self):
        with pytest.raises(Exception):
            EvidenceItem(source="k8s", summary="test", confidence=1.5)
        with pytest.raises(Exception):
            EvidenceItem(source="k8s", summary="test", confidence=-0.1)

    def test_optional_fields_default_none(self):
        ev = EvidenceItem(source="code", summary="risky deploy")
        assert ev.timestamp is None
        assert ev.service is None
        assert ev.namespace is None
        assert ev.raw_ref is None


# ── AgentFinding ──────────────────────────────────────────────────────────────

class TestAgentFinding:
    def _make_ev(self, source="k8s", signal="oom", sev="critical"):
        return EvidenceItem(
            source=source, summary="test signal",
            signal_type=signal, severity=sev,
            service="catalog-api", namespace="production",
            raw_ref="pod/catalog-api-xxx", confidence=0.95,
        )

    def test_todo_example_shape(self):
        """Exact shape from the TODO spec."""
        finding = AgentFinding(
            agent="k8s",
            issue="catalog-api pod restarted due to OOMKilled",
            evidence=[
                EvidenceItem(
                    timestamp="2026-05-29T10:12:00Z",
                    source="k8s",
                    service="catalog-api",
                    namespace="production",
                    severity="critical",
                    signal_type="oom",
                    summary="Pod catalog-api-xxx restarted with exit code 137 / OOMKilled",
                    raw_ref="pod/catalog-api-xxx",
                    confidence=0.95,
                )
            ],
            metrics={"restart_count": 3, "memory_limit": "600Mi"},
            timeline=[],
            suspected_root_cause="catalog-api memory limit exceeded",
            confidence="high",
            called_service=None,
            limitations=[],
        )
        assert finding.agent == "k8s"
        assert finding.confidence == "high"
        assert finding.called_service is None
        assert len(finding.evidence) == 1
        assert finding.evidence[0].signal_type == "oom"
        assert finding.limitations == []

    def test_defaults(self):
        f = AgentFinding(agent="gcp")
        assert f.issue == ""
        assert f.evidence == []
        assert f.metrics == {}
        assert f.timeline == []
        assert f.suspected_root_cause is None
        assert f.confidence == "low"
        assert f.called_service is None
        assert f.limitations == []

    def test_all_four_agents(self):
        for agent in ("k8s", "gcp", "code", "knowledge"):
            f = AgentFinding(agent=agent)
            assert f.agent == agent

    def test_invalid_agent_rejected(self):
        with pytest.raises(Exception):
            AgentFinding(agent="prometheus")

    def test_invalid_confidence_rejected(self):
        with pytest.raises(Exception):
            AgentFinding(agent="k8s", confidence="very_high")

    def test_no_raw_field(self):
        """AgentFinding must NOT have a 'raw' field — enforces no raw dumps."""
        f = AgentFinding(agent="k8s")
        assert not hasattr(f, "raw")

    def test_limitations_list(self):
        f = AgentFinding(agent="k8s", limitations=["no previous crash logs", "metrics not collected"])
        assert len(f.limitations) == 2

    def test_model_dump_shape(self):
        f = AgentFinding(agent="k8s", issue="test", confidence="high")
        d = f.model_dump()
        assert set(d.keys()) == {
            "agent", "issue", "evidence", "metrics", "timeline",
            "suspected_root_cause", "confidence", "called_service", "limitations",
        }


# ── Backward-compat aliases ───────────────────────────────────────────────────

class TestBackwardCompatAliases:
    def test_k8s_finding_is_agent_finding(self):
        from src.agents.k8s.schema import K8sFinding
        assert K8sFinding is AgentFinding

    def test_gcp_finding_is_agent_finding(self):
        from src.agents.gcp.schema import GCPFinding
        assert GCPFinding is AgentFinding

    def test_code_finding_is_agent_finding(self):
        from src.agents.code.schema import CodeFinding
        assert CodeFinding is AgentFinding

    def test_knowledge_finding_is_agent_finding(self):
        from src.agents.knowledge.schema import KnowledgeFinding
        assert KnowledgeFinding is AgentFinding

    def test_k8s_evidence_is_evidence_item(self):
        from src.agents.k8s.schema import K8sEvidence
        assert K8sEvidence is EvidenceItem

    def test_gcp_evidence_is_evidence_item(self):
        from src.agents.gcp.schema import GCPEvidence
        assert GCPEvidence is EvidenceItem


# ── collect_findings_node ─────────────────────────────────────────────────────

class TestCollectFindingsNode:
    def _make_finding(self, agent: str, signal: str = "oom", sev: str = "critical") -> dict:
        return AgentFinding(
            agent=agent,
            issue=f"{agent} issue",
            evidence=[EvidenceItem(
                source=agent,
                service=f"{agent}-svc",
                namespace="production",
                severity=sev,
                signal_type=signal,
                summary=f"{agent} signal detected",
                raw_ref=f"{agent}/ref-1",
                confidence=0.9,
            )],
            suspected_root_cause=f"{agent} root cause",
            confidence="high",
        ).model_dump()

    def test_collects_from_all_four_agents(self):
        from src.graph.nodes.collect_findings import collect_findings_node
        state = {
            "k8s_findings":       self._make_finding("k8s"),
            "gcp_findings":       self._make_finding("gcp", "latency", "error"),
            "code_findings":      self._make_finding("code", "deployment", "warning"),
            "knowledge_findings": self._make_finding("knowledge", "dependency", "info"),
        }
        result = collect_findings_node(state)
        items = result["evidence_items"]
        assert len(items) == 4
        sources = {i["source"] for i in items}
        assert sources == {"k8s", "gcp", "code", "knowledge"}

    def test_standardized_field_names(self):
        from src.graph.nodes.collect_findings import collect_findings_node
        state = {"k8s_findings": self._make_finding("k8s")}
        result = collect_findings_node(state)
        item = result["evidence_items"][0]
        # All standard fields must be present
        for field in ("source", "agent", "service", "namespace", "severity",
                      "signal_type", "summary", "raw_ref", "confidence",
                      "issue", "suspected_root_cause"):
            assert field in item, f"missing field: {field}"

    def test_backward_compat_aliases_present(self):
        """signal and description aliases must be present for downstream nodes."""
        from src.graph.nodes.collect_findings import collect_findings_node
        state = {"k8s_findings": self._make_finding("k8s")}
        result = collect_findings_node(state)
        item = result["evidence_items"][0]
        assert "signal" in item       # alias for signal_type
        assert "description" in item  # alias for summary

    def test_deduplication(self):
        from src.graph.nodes.collect_findings import collect_findings_node
        finding = self._make_finding("k8s")
        state = {"k8s_findings": finding, "gcp_findings": None,
                 "code_findings": None, "knowledge_findings": None}
        result = collect_findings_node(state)
        # Same finding twice in same source — only one item
        assert len(result["evidence_items"]) == 1

    def test_empty_state_returns_empty_list(self):
        from src.graph.nodes.collect_findings import collect_findings_node
        result = collect_findings_node({})
        assert result["evidence_items"] == []

    def test_finding_with_no_evidence_items_adds_synthetic(self):
        from src.graph.nodes.collect_findings import collect_findings_node
        finding = AgentFinding(agent="gcp", issue="high error rate", evidence=[]).model_dump()
        state = {"gcp_findings": finding}
        result = collect_findings_node(state)
        assert len(result["evidence_items"]) == 1
        assert result["evidence_items"][0]["summary"] == "high error rate"

    def test_called_service_propagated(self):
        from src.graph.nodes.collect_findings import collect_findings_node
        finding = AgentFinding(
            agent="knowledge",
            issue="upstream failure",
            evidence=[EvidenceItem(source="knowledge", summary="catalog-api is upstream", signal_type="dependency")],
            called_service="catalog-api",
        ).model_dump()
        state = {"knowledge_findings": finding}
        result = collect_findings_node(state)
        assert result["evidence_items"][0]["called_service"] == "catalog-api"


# ── evidence_ranking_node ─────────────────────────────────────────────────────

class TestEvidenceRankingNode:
    def test_ranks_critical_above_info(self):
        from src.graph.nodes.evidence_ranking import evidence_ranking_node
        state = {
            "evidence_items": [
                {"source": "k8s", "severity": "info",     "confidence": 0.5, "signal_type": "unknown", "summary": "low"},
                {"source": "k8s", "severity": "critical", "confidence": 0.9, "signal_type": "oom",     "summary": "high"},
            ]
        }
        result = evidence_ranking_node(state)
        ranked = result["ranked_evidence"]
        assert ranked[0]["severity"] == "critical"

    def test_rank_score_present(self):
        from src.graph.nodes.evidence_ranking import evidence_ranking_node
        state = {
            "evidence_items": [
                {"source": "gcp", "severity": "error", "confidence": 0.8, "signal_type": "latency", "summary": "latency spike"},
            ]
        }
        result = evidence_ranking_node(state)
        assert "rank_score" in result["ranked_evidence"][0]

    def test_empty_items_returns_empty(self):
        from src.graph.nodes.evidence_ranking import evidence_ranking_node
        result = evidence_ranking_node({"evidence_items": []})
        assert result["ranked_evidence"] == []
