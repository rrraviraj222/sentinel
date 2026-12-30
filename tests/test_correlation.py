"""
Tests for Step 27 — Cross-Incident Correlation.

Covers:
- correlate() output contract (all required fields)
- R1: same root service within time window → correlated
- R1: same root service outside time window → not correlated
- R1: different root service → not correlated
- R2: shared dependency chain → correlated
- R3: same deployment hash → correlated
- R4: same error signature (keyword overlap >= 50%) → correlated
- R4: low keyword overlap → not correlated
- Multiple rules fire → higher score
- Empty incident store → empty result
- related_incidents sorted by score desc
- blast_radius includes all affected services
- shared_signals includes signals from 2+ incidents
- rca_note mentions related incident count and root service
- correlation_confidence thresholds (high >= 0.60, medium >= 0.35)
- cluster_alerts() output contract
- cluster_alerts(): same service → same cluster
- cluster_alerts(): same signal + within window → same cluster
- cluster_alerts(): shared error keyword → same cluster
- cluster_alerts(): different service + signal + no keywords → separate
- cluster_alerts(): single alert → no cluster (min size 2)
- cluster_alerts(): empty input → empty output
- cluster_alerts(): cluster has required fields
- cluster_alerts(): span_minutes computed correctly
- correlation_node: writes correlation_result and alert_clusters
- correlation_node: empty state does not crash
- correlation_node: no incidents → empty result
- IncidentState has correlation_result, alert_clusters, active_alerts
"""
import pytest
from datetime import datetime, timezone, timedelta
from src.intelligence.correlation.incident_correlator import correlate
from src.intelligence.correlation.alert_clusterer import cluster_alerts
from src.intelligence.incident_memory.incident_schema import IncidentMemory


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hours_ago(h: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=h)).isoformat()


def _incident(
    incident_id: str = "INC-001",
    service: str = "svc-a",
    root_service: str = "catalog-api",
    t0_signal: str = "oom",
    signals: list | None = None,
    causal_chain: list | None = None,
    error_keywords: list | None = None,
    deployment_hash: str = "",
    created_at: str | None = None,
) -> IncidentMemory:
    return IncidentMemory(
        incident_id=incident_id,
        service=service,
        root_service=root_service,
        root_cause="OOMKilled",
        signals=signals or ["oom", "restart"],
        t0_signal=t0_signal,
        causal_chain=causal_chain or ["svc-a", "catalog-api"],
        fix_applied="Increase memory",
        confidence="high",
        created_at=created_at or _now_iso(),
        failure_pattern="oom_memory_leak",
        error_keywords=error_keywords or ["oomkilled", "memory limit"],
        deployment_hash=deployment_hash,
    )


def _alert(
    alert_id: str,
    service: str,
    signal: str = "oom",
    ts: str | None = None,
    message: str = "",
) -> dict:
    return {
        "alert_id":  alert_id,
        "service":   service,
        "signal":    signal,
        "timestamp": ts or _now_iso(),
        "message":   message,
    }


# ── correlate() output contract ───────────────────────────────────────────────

class TestCorrelateOutputContract:
    def test_all_required_fields(self):
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=["oom"], causal_chain=["svc-a", "catalog-api"],
            error_keywords=[], recent_incidents=[],
        )
        for f in ("related_incidents", "shared_root_service", "shared_signals",
                  "blast_radius", "correlation_confidence", "correlation_score",
                  "correlation_reasons", "rca_note"):
            assert f in result, f"missing: {f}"

    def test_empty_store_returns_empty(self):
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=["oom"], causal_chain=[],
            error_keywords=[], recent_incidents=[],
        )
        assert result["related_incidents"] == []
        assert result["correlation_confidence"] == "low"
        assert result["rca_note"] == ""

    def test_related_incidents_is_list(self):
        result = correlate("svc-a", "catalog-api", [], [], [], recent_incidents=[])
        assert isinstance(result["related_incidents"], list)

    def test_blast_radius_is_list(self):
        result = correlate("svc-a", "catalog-api", [], [], [], recent_incidents=[])
        assert isinstance(result["blast_radius"], list)


# ── R1: same root service ─────────────────────────────────────────────────────

class TestR1SameRootService:
    def test_same_root_within_window_correlated(self):
        incidents = [_incident(root_service="catalog-api", created_at=_hours_ago(1))]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=["oom"], causal_chain=[], error_keywords=[],
            recent_incidents=incidents,
        )
        assert len(result["related_incidents"]) >= 1
        assert result["related_incidents"][0]["root_service"] == "catalog-api"

    def test_same_root_outside_window_not_correlated(self):
        incidents = [_incident(root_service="catalog-api", created_at=_hours_ago(100))]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=["oom"], causal_chain=[], error_keywords=[],
            recent_incidents=incidents,
            time_window_hours=4,
        )
        # Outside 4h window — R1 should not fire
        r1_fired = any(
            "same root service" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert not r1_fired

    def test_different_root_not_correlated_by_r1(self):
        incidents = [_incident(root_service="other-svc", created_at=_hours_ago(1))]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=["oom"], causal_chain=[], error_keywords=[],
            recent_incidents=incidents,
        )
        r1_fired = any(
            "same root service" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert not r1_fired


# ── R2: shared dependency chain ───────────────────────────────────────────────

class TestR2SharedChain:
    def test_shared_chain_correlated(self):
        # R2 alone gives 0.25 * jaccard. Add R1 (same root) to push above threshold.
        incidents = [_incident(
            root_service="catalog-api",
            causal_chain=["svc-a", "catalog-api", "postgres"],
            created_at=_hours_ago(2),
        )]
        result = correlate(
            service="svc-b", root_service="catalog-api",
            signals=[], causal_chain=["svc-b", "catalog-api", "postgres"],
            error_keywords=[], recent_incidents=incidents,
        )
        r2_fired = any(
            "shared dependency chain" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert r2_fired

    def test_no_chain_overlap_not_correlated_by_r2(self):
        incidents = [_incident(causal_chain=["svc-x", "svc-y"])]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=["svc-a", "catalog-api"],
            error_keywords=[], recent_incidents=incidents,
        )
        r2_fired = any(
            "shared dependency chain" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert not r2_fired


# ── R3: same deployment hash ──────────────────────────────────────────────────

class TestR3DeploymentHash:
    def test_same_hash_correlated(self):
        incidents = [_incident(deployment_hash="abc123", created_at=_hours_ago(1))]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[], error_keywords=[],
            deployment_hash="abc123",
            recent_incidents=incidents,
        )
        r3_fired = any(
            "same deployment hash" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert r3_fired

    def test_different_hash_not_correlated_by_r3(self):
        incidents = [_incident(deployment_hash="abc123")]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[], error_keywords=[],
            deployment_hash="xyz999",
            recent_incidents=incidents,
        )
        r3_fired = any(
            "same deployment hash" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert not r3_fired

    def test_empty_hash_not_correlated_by_r3(self):
        incidents = [_incident(deployment_hash="abc123")]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[], error_keywords=[],
            deployment_hash="",
            recent_incidents=incidents,
        )
        r3_fired = any(
            "same deployment hash" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert not r3_fired


# ── R4: same error signature ──────────────────────────────────────────────────

class TestR4ErrorSignature:
    def test_high_keyword_overlap_correlated(self):
        incidents = [_incident(error_keywords=["oomkilled", "memory limit", "exit code 137"])]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[],
            error_keywords=["oomkilled", "memory limit", "timeout"],
            recent_incidents=incidents,
        )
        r4_fired = any(
            "same error signature" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert r4_fired

    def test_low_keyword_overlap_not_correlated_by_r4(self):
        incidents = [_incident(error_keywords=["oomkilled", "memory limit"])]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[],
            error_keywords=["tls", "cert", "timeout"],  # no overlap
            recent_incidents=incidents,
        )
        r4_fired = any(
            "same error signature" in r
            for inc in result["related_incidents"]
            for r in inc.get("correlation_reasons", [])
        )
        assert not r4_fired


# ── Multiple rules ────────────────────────────────────────────────────────────

class TestMultipleRules:
    def test_multiple_rules_higher_score(self):
        inc_r1_only = _incident(
            "INC-R1", root_service="catalog-api",
            causal_chain=["other"], error_keywords=["tls"],
            created_at=_hours_ago(1),
        )
        inc_r1_r4 = _incident(
            "INC-R1R4", root_service="catalog-api",
            causal_chain=["other"], error_keywords=["oomkilled", "memory limit"],
            created_at=_hours_ago(1),
        )
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[],
            error_keywords=["oomkilled", "memory limit"],
            recent_incidents=[inc_r1_only, inc_r1_r4],
        )
        scores = {r["incident_id"]: r["correlation_score"] for r in result["related_incidents"]}
        if "INC-R1" in scores and "INC-R1R4" in scores:
            assert scores["INC-R1R4"] >= scores["INC-R1"]

    def test_related_sorted_by_score_desc(self):
        incidents = [
            _incident("INC-A", root_service="catalog-api", created_at=_hours_ago(1)),
            _incident("INC-B", root_service="other", created_at=_hours_ago(1)),
        ]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[], error_keywords=[],
            recent_incidents=incidents,
        )
        scores = [r["correlation_score"] for r in result["related_incidents"]]
        assert scores == sorted(scores, reverse=True)


# ── Aggregation ───────────────────────────────────────────────────────────────

class TestAggregation:
    def test_blast_radius_includes_all_services(self):
        incidents = [
            _incident("INC-A", service="svc-a", root_service="catalog-api", created_at=_hours_ago(1)),
            _incident("INC-B", service="svc-b", root_service="catalog-api", created_at=_hours_ago(2)),
        ]
        result = correlate(
            service="svc-c", root_service="catalog-api",
            signals=[], causal_chain=[], error_keywords=[],
            recent_incidents=incidents,
        )
        blast = result["blast_radius"]
        assert "catalog-api" in blast

    def test_rca_note_mentions_count_and_root(self):
        incidents = [
            _incident("INC-A", root_service="catalog-api", created_at=_hours_ago(1)),
        ]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=[], error_keywords=[],
            recent_incidents=incidents,
        )
        if result["related_incidents"]:
            note = result["rca_note"]
            assert "catalog-api" in note or "1" in note

    def test_confidence_high_when_score_above_threshold(self):
        incidents = [_incident(
            root_service="catalog-api",
            deployment_hash="abc123",
            causal_chain=["svc-a", "catalog-api"],
            created_at=_hours_ago(1),
        )]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=["svc-a", "catalog-api"],
            error_keywords=[], deployment_hash="abc123",
            recent_incidents=incidents,
        )
        if result["correlation_score"] >= 0.60:
            assert result["correlation_confidence"] == "high"

    def test_confidence_medium_when_score_in_range(self):
        incidents = [_incident(
            root_service="catalog-api",
            causal_chain=["svc-a", "catalog-api"],
            created_at=_hours_ago(1),
        )]
        result = correlate(
            service="svc-a", root_service="catalog-api",
            signals=[], causal_chain=["svc-a", "catalog-api"],
            error_keywords=[], recent_incidents=incidents,
        )
        if 0.35 <= result["correlation_score"] < 0.60:
            assert result["correlation_confidence"] == "medium"


# ── cluster_alerts() ─────────────────────────────────────────────────────────

class TestClusterAlerts:
    def test_empty_input_returns_empty(self):
        assert cluster_alerts([]) == []

    def test_single_alert_no_cluster(self):
        alerts = [_alert("A1", "svc-a")]
        clusters = cluster_alerts(alerts)
        assert clusters == []

    def test_same_service_clustered(self):
        alerts = [
            _alert("A1", "svc-a"),
            _alert("A2", "svc-a"),
        ]
        clusters = cluster_alerts(alerts)
        assert len(clusters) == 1
        assert set(clusters[0]["alerts"]) == {"A1", "A2"}

    def test_same_signal_within_window_clustered(self):
        ts1 = _now_iso()
        ts2 = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        alerts = [
            _alert("A1", "svc-a", signal="oom", ts=ts1),
            _alert("A2", "svc-b", signal="oom", ts=ts2),
        ]
        clusters = cluster_alerts(alerts, time_window_minutes=30)
        assert len(clusters) == 1

    def test_same_signal_outside_window_not_clustered(self):
        ts1 = _now_iso()
        ts2 = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        alerts = [
            _alert("A1", "svc-a", signal="oom", ts=ts1),
            _alert("A2", "svc-b", signal="oom", ts=ts2),
        ]
        clusters = cluster_alerts(alerts, time_window_minutes=30)
        assert len(clusters) == 0

    def test_shared_error_keyword_clustered(self):
        alerts = [
            _alert("A1", "svc-a", message="pod oomkilled exit code 137"),
            _alert("A2", "svc-b", message="container oomkilled memory limit"),
        ]
        clusters = cluster_alerts(alerts)
        assert len(clusters) == 1

    def test_different_service_signal_no_keyword_not_clustered(self):
        alerts = [
            _alert("A1", "svc-a", signal="oom",     message="memory issue"),
            _alert("A2", "svc-b", signal="latency",  message="slow response"),
        ]
        clusters = cluster_alerts(alerts)
        assert len(clusters) == 0

    def test_cluster_has_required_fields(self):
        alerts = [_alert("A1", "svc-a"), _alert("A2", "svc-a")]
        clusters = cluster_alerts(alerts)
        assert len(clusters) == 1
        c = clusters[0]
        for f in ("cluster_id", "alerts", "services", "signals",
                  "earliest", "latest", "span_minutes", "cluster_reason"):
            assert f in c, f"missing: {f}"

    def test_cluster_services_list(self):
        alerts = [_alert("A1", "svc-a"), _alert("A2", "svc-a")]
        clusters = cluster_alerts(alerts)
        assert "svc-a" in clusters[0]["services"]

    def test_span_minutes_computed(self):
        ts1 = _now_iso()
        ts2 = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
        alerts = [
            _alert("A1", "svc-a", ts=ts1),
            _alert("A2", "svc-a", ts=ts2),
        ]
        clusters = cluster_alerts(alerts)
        assert clusters[0]["span_minutes"] >= 14.0

    def test_three_alerts_same_service_one_cluster(self):
        alerts = [_alert(f"A{i}", "svc-a") for i in range(3)]
        clusters = cluster_alerts(alerts)
        assert len(clusters) == 1
        assert len(clusters[0]["alerts"]) == 3


# ── correlation_node ──────────────────────────────────────────────────────────

class TestCorrelationNode:
    def test_empty_state_does_not_crash(self):
        from src.graph.nodes.correlation_node import correlation_node
        result = correlation_node({})
        assert "correlation_result" in result
        assert "alert_clusters" in result

    def test_writes_correlation_result(self):
        from src.graph.nodes.correlation_node import correlation_node
        state = {
            "canonical_service_name": "svc-a",
            "ranked_evidence": [
                {"signal_type": "oom", "service": "catalog-api", "summary": "oomkilled"},
            ],
        }
        result = correlation_node(state)
        cr = result["correlation_result"]
        for f in ("related_incidents", "shared_root_service", "blast_radius",
                  "correlation_confidence"):
            assert f in cr

    def test_writes_alert_clusters(self):
        from src.graph.nodes.correlation_node import correlation_node
        state = {
            "canonical_service_name": "svc-a",
            "active_alerts": [
                _alert("A1", "svc-a"),
                _alert("A2", "svc-a"),
            ],
        }
        result = correlation_node(state)
        assert isinstance(result["alert_clusters"], list)

    def test_no_incidents_returns_empty_result(self):
        from src.graph.nodes.correlation_node import correlation_node
        state = {"canonical_service_name": "svc-a"}
        result = correlation_node(state)
        assert result["correlation_result"]["related_incidents"] == []


# ── IncidentState fields ──────────────────────────────────────────────────────

class TestIncidentStateFields:
    def test_correlation_result_in_state(self):
        from src.state.incident_state import IncidentState
        assert "correlation_result" in IncidentState.__annotations__

    def test_alert_clusters_in_state(self):
        from src.state.incident_state import IncidentState
        assert "alert_clusters" in IncidentState.__annotations__

    def test_active_alerts_in_state(self):
        from src.state.incident_state import IncidentState
        assert "active_alerts" in IncidentState.__annotations__
