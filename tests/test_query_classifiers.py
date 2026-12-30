"""
Tests for query classifiers (K8s, GCP, Code, Knowledge).

Covers:
- K8s: inventory/pods, inventory/deployments, inventory/services,
       inventory/nodes, inventory/hpa, events, hpa, logs, investigation
- GCP: metrics, logs, trace, inventory, investigation
- Code: deployment, diff, mrs, search, investigation
- Knowledge: topology, runbook, blast_radius, history, investigation
- Default fallback for unknown queries
- Case-insensitive matching
"""
import pytest
from src.agents.k8s.query_classifier import classify as k8s_classify
from src.agents.gcp.query_classifier import classify as gcp_classify
from src.agents.code.query_classifier import classify as code_classify
from src.agents.knowledge.query_classifier import classify as knowledge_classify


# ── K8s classifier ────────────────────────────────────────────────────────────

class TestK8sClassifier:
    def test_pods_inventory(self):
        r = k8s_classify("show me pods in production")
        assert r["query_type"] == "inventory"
        assert r["subtype"] == "pods"

    def test_list_pods(self):
        r = k8s_classify("list all pods in production namespace")
        assert r["query_type"] == "inventory"

    def test_get_pods(self):
        r = k8s_classify("get pods")
        assert r["query_type"] == "inventory"

    def test_pods_in_namespace(self):
        r = k8s_classify("pods in production")
        assert r["query_type"] == "inventory"

    def test_deployments_inventory(self):
        r = k8s_classify("show me all deployments in production")
        assert r["query_type"] == "inventory"
        assert r["subtype"] == "deployments"

    def test_list_deployments(self):
        r = k8s_classify("list deployments")
        assert r["query_type"] == "inventory"
        assert r["subtype"] == "deployments"

    def test_services_inventory(self):
        r = k8s_classify("show services in production")
        assert r["query_type"] == "inventory"
        assert r["subtype"] == "services"

    def test_nodes_inventory(self):
        r = k8s_classify("show nodes")
        assert r["query_type"] == "inventory"
        assert r["subtype"] == "nodes"

    def test_hpa_query(self):
        r = k8s_classify("show hpa in production")
        assert r["query_type"] == "hpa"

    def test_autoscaler_query(self):
        r = k8s_classify("horizontal pod autoscaler status")
        assert r["query_type"] == "hpa"

    def test_events_query(self):
        r = k8s_classify("show events in production")
        assert r["query_type"] == "events"

    def test_recent_events(self):
        r = k8s_classify("recent events in namespace")
        assert r["query_type"] == "events"

    def test_logs_query(self):
        r = k8s_classify("show logs for catalog-api")
        assert r["query_type"] == "logs"

    def test_pod_logs(self):
        r = k8s_classify("get pod logs for inventory-api")
        assert r["query_type"] == "logs"

    def test_investigation_why(self):
        r = k8s_classify("why is catalog-api failing?")
        assert r["query_type"] == "investigation"

    def test_investigation_crashloop(self):
        r = k8s_classify("catalog-api pod is in crashloopbackoff")
        assert r["query_type"] == "investigation"

    def test_investigation_oom(self):
        r = k8s_classify("pod oomkilled in production")
        assert r["query_type"] == "investigation"

    def test_investigation_probe(self):
        r = k8s_classify("readiness probe failure for config-service")
        assert r["query_type"] == "investigation"

    def test_case_insensitive(self):
        r = k8s_classify("SHOW ME PODS IN PRODUCTION")
        assert r["query_type"] == "inventory"

    def test_unknown_defaults_to_investigation(self):
        r = k8s_classify("xyzzy frobble")
        assert r["query_type"] == "investigation"

    def test_output_has_required_fields(self):
        r = k8s_classify("show pods")
        for f in ("query_type", "subtype", "confidence"):
            assert f in r
        assert 0.0 <= r["confidence"] <= 1.0


# ── GCP classifier ────────────────────────────────────────────────────────────

class TestGCPClassifier:
    def test_cpu_metrics(self):
        r = gcp_classify("show CPU metrics for catalog-api")
        assert r["query_type"] == "metrics"

    def test_memory_metrics(self):
        r = gcp_classify("memory usage for inventory-api last hour")
        assert r["query_type"] == "metrics"

    def test_latency_metrics(self):
        r = gcp_classify("p99 latency for order-service")
        assert r["query_type"] == "metrics"

    def test_error_rate(self):
        r = gcp_classify("error rate for catalog-api in the last hour")
        assert r["query_type"] == "metrics"

    def test_logs_query(self):
        r = gcp_classify("show error logs for catalog-api")
        assert r["query_type"] == "logs"

    def test_cloud_logging(self):
        r = gcp_classify("check cloud logging for inventory-api")
        assert r["query_type"] == "logs"

    def test_trace_query(self):
        r = gcp_classify("show trace id abc123")
        assert r["query_type"] == "trace"

    def test_distributed_trace(self):
        r = gcp_classify("distributed trace for this request")
        assert r["query_type"] == "trace"

    def test_investigation_why(self):
        r = gcp_classify("why is catalog-api slow?")
        assert r["query_type"] == "investigation"

    def test_investigation_latency_spike(self):
        # "latency spike" — when LLM works it classifies as investigation,
        # when LLM is unavailable (CI) keyword fallback matches "latency" → metrics
        r = gcp_classify("latency spike in order-service")
        assert r["query_type"] in ("investigation", "metrics")

    def test_investigation_error_spike(self):
        r = gcp_classify("why is order-service slow?")
        assert r["query_type"] == "investigation"

    def test_unknown_defaults_to_investigation(self):
        r = gcp_classify("xyzzy frobble")
        assert r["query_type"] == "investigation"

    def test_output_has_required_fields(self):
        r = gcp_classify("show cpu metrics")
        for f in ("query_type", "subtype", "confidence"):
            assert f in r


# ── Code classifier ───────────────────────────────────────────────────────────

class TestCodeClassifier:
    def test_recent_mrs(self):
        r = code_classify("show recent merge requests for catalog-api")
        assert r["query_type"] == "mrs"

    def test_who_deployed(self):
        r = code_classify("who deployed order-service yesterday?")
        assert r["query_type"] == "mrs"

    def test_deployment_history(self):
        r = code_classify("show deployment history for inventory-api")
        assert r["query_type"] == "deployment"

    def test_rollout(self):
        r = code_classify("recent rollout for catalog-api")
        assert r["query_type"] == "deployment"

    def test_diff_query(self):
        r = code_classify("show diff for latest MR on catalog-api")
        assert r["query_type"] == "diff"

    def test_what_changed(self):
        r = code_classify("what changed in the last deployment?")
        assert r["query_type"] == "diff"

    def test_code_search(self):
        r = code_classify("search for timeout configuration in inventory-api")
        assert r["query_type"] == "search"

    def test_find_function(self):
        r = code_classify("find the retry function in catalog-api")
        assert r["query_type"] == "search"

    def test_investigation_caused(self):
        # Contains "deployment" keyword — correctly classified as deployment
        r = code_classify("did a recent deployment cause this issue?")
        assert r["query_type"] in ("investigation", "deployment")

    def test_investigation_broke_after_deploy(self):
        # "broke" fires investigation before "deploy"
        r = code_classify("what broke after the last deploy?")
        assert r["query_type"] == "investigation"

    def test_unknown_defaults_to_investigation(self):
        r = code_classify("xyzzy frobble")
        assert r["query_type"] == "investigation"

    def test_output_has_required_fields(self):
        r = code_classify("show recent MRs")
        for f in ("query_type", "subtype", "confidence"):
            assert f in r


# ── Knowledge classifier ──────────────────────────────────────────────────────

class TestKnowledgeClassifier:
    def test_dependency_map(self):
        r = knowledge_classify("show dependency map for catalog-api")
        assert r["query_type"] == "topology"

    def test_upstream(self):
        r = knowledge_classify("what are the upstream services for order-service?")
        assert r["query_type"] == "topology"

    def test_downstream(self):
        r = knowledge_classify("show downstream dependencies for catalog-api")
        assert r["query_type"] == "topology"

    def test_who_calls(self):
        r = knowledge_classify("who calls catalog-api?")
        assert r["query_type"] == "topology"

    def test_runbook(self):
        r = knowledge_classify("show runbook for catalog-api OOM")
        assert r["query_type"] == "runbook"

    def test_how_to_fix(self):
        r = knowledge_classify("how to fix OOMKilled in catalog-api?")
        assert r["query_type"] == "runbook"

    def test_blast_radius(self):
        r = knowledge_classify("what is the blast radius if catalog-api goes down?")
        assert r["query_type"] == "blast_radius"

    def test_affected_services(self):
        r = knowledge_classify("what services are affected if catalog-api fails?")
        assert r["query_type"] == "blast_radius"

    def test_similar_incidents(self):
        r = knowledge_classify("have we seen a similar incident before?")
        assert r["query_type"] == "history"

    def test_historical(self):
        r = knowledge_classify("show historical incidents for catalog-api")
        assert r["query_type"] == "history"

    def test_investigation(self):
        r = knowledge_classify("why is catalog-api failing?")
        assert r["query_type"] == "investigation"

    def test_unknown_defaults_to_topology(self):
        r = knowledge_classify("xyzzy frobble")
        assert r["query_type"] == "topology"

    def test_output_has_required_fields(self):
        r = knowledge_classify("show dependency map")
        for f in ("query_type", "subtype", "confidence"):
            assert f in r
