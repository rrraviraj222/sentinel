"""
Failure Intelligence Regression Test
======================================
Validates the engine using the POR incident pattern expressed as
GENERIC failure semantics — no service-specific or technology-specific terms.

The same test must pass for any service that exhibits:
  DATA_VOLUME_GROWTH -> RESOURCE_EXHAUSTION -> CONSUMER_DEATH
  -> BACKPRESSURE -> DB_CONTENTION / EXTERNAL_ARTIFACT_MISSING

Success criteria:
  - OOM/data-growth evidence -> ROOT_CAUSE
  - Consumer/worker death -> PROPAGATION
  - DB conflicts, artifact missing, gRPC timeouts -> SYMPTOM
  - Symptoms must NOT be primary root cause when OOM exists
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
logging.disable(logging.CRITICAL)

from src.graph.intelligence.failure_intelligence import (
    classify_failure_signal,
    classify_evidence_batch,
    build_failure_chain,
    ROOT_CAUSE, PROPAGATION, SYMPTOM, NOISE,
    RESOURCE_EXHAUSTION, CONSUMER_DEATH, DATA_VOLUME_GROWTH,
    DB_CONTENTION, EXTERNAL_ARTIFACT_MISSING, RETRY_STORM,
    TIMEOUT_AMPLIFICATION, BACKPRESSURE,
)

# ── Generic incident evidence (no POR/PlanVariants/RabbitMQ/MassTransit) ─────
# Represents: data volume growth -> OOM -> consumer death -> symptoms

GENERIC_EVIDENCE = [
    # ROOT CAUSE — data volume growth (earliest)
    {
        "service": "compute-worker",
        "signal": "Table size grew significantly — cleanup disabled in recent commit",
        "description": "Cleaning mechanism disabled, causing unbounded growth of records",
        "timestamp": "2026-05-11T17:45:00Z",
        "source": "code_analysis",
    },
    # ROOT CAUSE — OOM (second earliest)
    {
        "service": "compute-worker",
        "signal": "OutOfMemoryException thrown when loading excessive records into memory",
        "description": "Failed to allocate memory — data volume exceeded safe single-operation threshold",
        "timestamp": "2026-05-11T17:48:00Z",
        "source": "app_logs",
    },
    # PROPAGATION — consumer/worker death
    {
        "service": "compute-worker",
        "signal": "Consumer stopped — worker thread terminated after memory failure",
        "description": "Async worker thread died. Connection to message broker closed.",
        "timestamp": "2026-05-11T17:52:00Z",
        "source": "app_logs",
    },
    # PROPAGATION — backpressure
    {
        "service": "compute-worker",
        "signal": "Messages not consumed — processing stalled",
        "description": "After worker death, no messages were being consumed from queue",
        "timestamp": "2026-05-11T17:55:00Z",
        "source": "app_logs",
    },
    # PROPAGATION — retry storm
    {
        "service": "compute-worker",
        "signal": "Retry exhausted — redelivery attempt 4 failed",
        "description": "Broker retried the message four times under memory pressure",
        "timestamp": "2026-05-11T17:58:00Z",
        "source": "app_logs",
    },
    # SYMPTOM — DB contention (after OOM)
    {
        "service": "compute-worker",
        "signal": "Duplicate key violation — unique constraint error 23505",
        "description": "Database duplicate key violation caused by retry storm",
        "timestamp": "2026-05-11T18:10:00Z",
        "source": "app_logs",
    },
    # SYMPTOM — DB serialization (after OOM)
    {
        "service": "compute-worker",
        "signal": "Serialization failure error 40001 — could not serialize access",
        "description": "Database serialization conflict under concurrent worker load",
        "timestamp": "2026-05-11T18:12:00Z",
        "source": "app_logs",
    },
    # SYMPTOM — artifact missing (after OOM)
    {
        "service": "compute-worker",
        "signal": "Artifact not found — blob not found in object storage",
        "description": "Object storage artifact missing — job failed to retrieve required file",
        "timestamp": "2026-05-11T18:15:00Z",
        "source": "app_logs",
    },
    # SYMPTOM — gRPC timeout (after OOM)
    {
        "service": "api-service",
        "signal": "gRPC deadline exceeded — context deadline exceeded",
        "description": "gRPC calls hanging indefinitely due to no timeout configured",
        "timestamp": "2026-05-11T18:30:00Z",
        "source": "k8s_events",
    },
    # SYMPTOM — HTTP 5xx (after OOM)
    {
        "service": "api-service",
        "signal": "HTTP 503 service unavailable — all endpoints unreachable",
        "description": "API appeared down to all callers",
        "timestamp": "2026-05-11T19:00:00Z",
        "source": "app_logs",
    },
]


# ── Individual signal classification tests ────────────────────────────────────

def test_data_volume_growth_is_root_cause():
    r = classify_failure_signal(GENERIC_EVIDENCE[0])
    assert r["role"] == ROOT_CAUSE, f"Expected ROOT_CAUSE got {r['role']}"
    assert r["category"] == DATA_VOLUME_GROWTH, f"Expected DATA_VOLUME_GROWTH got {r['category']}"
    assert r["score"] >= 0.80
    return f"DATA_VOLUME_GROWTH ROOT_CAUSE score={r['score']}"


def test_oom_is_root_cause():
    r = classify_failure_signal(GENERIC_EVIDENCE[1])
    assert r["role"] == ROOT_CAUSE, f"Expected ROOT_CAUSE got {r['role']}"
    assert r["category"] == RESOURCE_EXHAUSTION, f"Expected RESOURCE_EXHAUSTION got {r['category']}"
    assert r["score"] >= 0.85
    return f"RESOURCE_EXHAUSTION ROOT_CAUSE score={r['score']}"


def test_consumer_death_is_propagation():
    r = classify_failure_signal(GENERIC_EVIDENCE[2])
    assert r["role"] == PROPAGATION, f"Expected PROPAGATION got {r['role']}"
    return f"CONSUMER_DEATH PROPAGATION score={r['score']}"


def test_db_duplicate_key_is_symptom():
    r = classify_failure_signal(GENERIC_EVIDENCE[5])
    assert r["role"] == SYMPTOM, f"Expected SYMPTOM got {r['role']}"
    assert r["category"] == DB_CONTENTION
    return f"DB_CONTENTION SYMPTOM score={r['score']}"


def test_db_serialization_is_symptom():
    r = classify_failure_signal(GENERIC_EVIDENCE[6])
    assert r["role"] == SYMPTOM, f"Expected SYMPTOM got {r['role']}"
    assert r["category"] == DB_CONTENTION
    return f"DB_CONTENTION SYMPTOM score={r['score']}"


def test_artifact_missing_is_symptom():
    r = classify_failure_signal(GENERIC_EVIDENCE[7])
    assert r["role"] == SYMPTOM, f"Expected SYMPTOM got {r['role']}"
    assert r["category"] == EXTERNAL_ARTIFACT_MISSING
    return f"EXTERNAL_ARTIFACT_MISSING SYMPTOM score={r['score']}"


def test_grpc_timeout_is_symptom():
    r = classify_failure_signal(GENERIC_EVIDENCE[8])
    assert r["role"] == SYMPTOM, f"Expected SYMPTOM got {r['role']}"
    return f"TIMEOUT_AMPLIFICATION SYMPTOM score={r['score']}"


# ── Full chain tests ──────────────────────────────────────────────────────────

def test_primary_root_cause_is_oom_or_data_growth():
    classified = classify_evidence_batch(GENERIC_EVIDENCE)
    chain = build_failure_chain(classified)
    primary = chain["primary_root_cause"]
    assert primary is not None, "primary_root_cause must not be None"
    cat = primary.get("failure_category")
    assert cat in (RESOURCE_EXHAUSTION, DATA_VOLUME_GROWTH), \
        f"Primary must be OOM or DATA_VOLUME_GROWTH, got {cat}"
    return f"primary={cat} score={primary.get('failure_score')}"


def test_db_and_artifact_not_primary():
    classified = classify_evidence_batch(GENERIC_EVIDENCE)
    chain = build_failure_chain(classified)
    cat = chain["primary_root_cause"].get("failure_category")
    assert cat not in (DB_CONTENTION, EXTERNAL_ARTIFACT_MISSING), \
        f"DB/artifact must NOT be primary when OOM exists, got {cat}"
    return f"confirmed: {cat} is not DB/artifact"


def test_propagation_chain_has_consumer_or_backpressure():
    classified = classify_evidence_batch(GENERIC_EVIDENCE)
    chain = build_failure_chain(classified)
    prop_cats = [e.get("failure_category") for e in chain["propagation_chain"]]
    assert any(c in prop_cats for c in (CONSUMER_DEATH, BACKPRESSURE, RETRY_STORM)), \
        f"Propagation must have consumer/backpressure/retry, got {prop_cats}"
    return f"propagation={prop_cats}"


def test_symptoms_contain_db_and_artifact():
    classified = classify_evidence_batch(GENERIC_EVIDENCE)
    chain = build_failure_chain(classified)
    sym_cats = {e.get("failure_category") for e in chain["symptoms"]}
    assert DB_CONTENTION in sym_cats, f"DB_CONTENTION missing from symptoms: {sym_cats}"
    assert EXTERNAL_ARTIFACT_MISSING in sym_cats, f"EXTERNAL_ARTIFACT_MISSING missing: {sym_cats}"
    return f"symptoms={sym_cats}"


def test_temporal_demotion_of_late_db_errors():
    classified = classify_evidence_batch(GENERIC_EVIDENCE)
    for item in classified:
        if item.get("failure_category") in (DB_CONTENTION, EXTERNAL_ARTIFACT_MISSING):
            assert item.get("failure_role") == SYMPTOM, \
                f"Late DB/artifact error must be SYMPTOM, got {item.get('failure_role')}"
    return "all late DB/artifact errors are SYMPTOM"


def test_no_service_specific_terms_in_patterns():
    """Verify the engine pattern table contains no hardcoded service/tech names."""
    from src.graph.intelligence.failure_intelligence import _SIGNAL_PATTERNS
    forbidden = [
        "planvariant", "order-service", "masstransit", "rabbitmq",
        "amqp", "pk_plan", "computeplan", "por ",
    ]
    for patterns, category, role, score in _SIGNAL_PATTERNS:
        for p in patterns:
            for f in forbidden:
                assert f not in p.lower(), \
                    f"Hardcoded term '{f}' found in pattern '{p}' for {category}"
    return "no hardcoded service/tech terms in pattern table"


# ── Runner ────────────────────────────────────────────────────────────────────

TESTS = [
    test_data_volume_growth_is_root_cause,
    test_oom_is_root_cause,
    test_consumer_death_is_propagation,
    test_db_duplicate_key_is_symptom,
    test_db_serialization_is_symptom,
    test_artifact_missing_is_symptom,
    test_grpc_timeout_is_symptom,
    test_primary_root_cause_is_oom_or_data_growth,
    test_db_and_artifact_not_primary,
    test_propagation_chain_has_consumer_or_backpressure,
    test_symptoms_contain_db_and_artifact,
    test_temporal_demotion_of_late_db_errors,
    test_no_service_specific_terms_in_patterns,
]


def run():
    passed = 0
    failed = 0
    print("=" * 60)
    print("Failure Intelligence Regression (generic)")
    print("=" * 60)
    for test in TESTS:
        name = test.__name__.replace("test_", "").replace("_", " ")
        try:
            detail = test()
            print(f"PASS: {name} [{detail}]")
            passed += 1
        except AssertionError as e:
            print(f"FAIL: {name}: {e}")
            failed += 1
        except Exception as e:
            print(f"ERROR: {name}: {e}")
            failed += 1
    print("=" * 60)
    print(f"Results: {passed}/{len(TESTS)} passed")
    return failed == 0


if __name__ == "__main__":
    ok = run()
    sys.exit(0 if ok else 1)
