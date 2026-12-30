import sys, logging
sys.path.insert(0, '.')
logging.disable(logging.CRITICAL)

from src.graph.intelligence.failure_intelligence import (
    classify_evidence_batch, build_failure_chain,
    RESOURCE_EXHAUSTION, DATA_VOLUME_GROWTH, CONSUMER_DEATH,
    BACKPRESSURE, RETRY_STORM, DB_CONTENTION, EXTERNAL_ARTIFACT_MISSING,
)

POR = [
    {'service': 'order-service-compute', 'signal': 'System.OutOfMemoryException thrown during PlanVariants processing', 'timestamp': '2026-05-11T17:48:00Z'},
    {'service': 'order-service-compute', 'signal': 'PlanVariants table size grew - cleaning mechanism disabled', 'timestamp': '2026-05-11T17:45:00Z'},
    {'service': 'order-service-compute', 'signal': 'MassTransit consumer stopped consumer connection lost', 'timestamp': '2026-05-11T17:52:00Z'},
    {'service': 'order-service-compute', 'signal': 'Messages not consumed from queue processing stalled', 'timestamp': '2026-05-11T17:55:00Z'},
    {'service': 'order-service-compute', 'signal': 'MassTransit retry redelivery attempt 4', 'timestamp': '2026-05-11T17:58:00Z'},
    {'service': 'order-service-compute', 'signal': 'Duplicate key violation PK_PlanStatisticsResult error 23505', 'timestamp': '2026-05-11T18:10:00Z'},
    {'service': 'order-service-compute', 'signal': 'Serialization failure error 40001', 'timestamp': '2026-05-11T18:12:00Z'},
    {'service': 'order-service-compute', 'signal': 'S3 path not present for ComputePlanConsumer', 'timestamp': '2026-05-11T18:15:00Z'},
    {'service': 'order-service-api', 'signal': 'grpc deadline exceeded health rpc did not complete within 1s', 'timestamp': '2026-05-11T18:30:00Z'},
    {'service': 'order-service-api', 'signal': 'HTTP 503 service unavailable', 'timestamp': '2026-05-11T19:00:00Z'},
]

classified = classify_evidence_batch(POR)
chain = build_failure_chain(classified)
p = chain['primary_root_cause']
prop = [e.get('failure_category') for e in chain['propagation_chain']]
syms = [e.get('failure_category') for e in chain['symptoms']]

print('PRIMARY:', p.get('failure_category'), 'score=' + str(p.get('failure_score')))
print('PROPAGATION:', prop)
print('SYMPTOMS:', syms)
print()

checks = [
    ('OOM/table-growth is ROOT_CAUSE', p.get('failure_category') in (RESOURCE_EXHAUSTION, DATA_VOLUME_GROWTH)),
    ('S3/DB not primary root cause', p.get('failure_category') not in (DB_CONTENTION, EXTERNAL_ARTIFACT_MISSING)),
    ('Propagation has consumer/backpressure/retry', any(c in prop for c in (CONSUMER_DEATH, BACKPRESSURE, RETRY_STORM))),
    ('Symptoms contain DB_CONTENTION', DB_CONTENTION in syms),
    ('Symptoms contain EXTERNAL_ARTIFACT_MISSING', EXTERNAL_ARTIFACT_MISSING in syms),
]

passed = sum(1 for _, ok in checks if ok)
for name, ok in checks:
    print(('PASS' if ok else 'FAIL') + ': ' + name)

print()
print('Results: ' + str(passed) + '/' + str(len(checks)) + ' passed')
sys.exit(0 if passed == len(checks) else 1)
