"""
Metric Classification Vocabulary
==================================
Single source of truth for metric observability categories.
Used by:
  - metric_discovery.py   (classifies discovered metric names → categories)
  - metrics_signals.py    (classifies profile query keys → anomaly categories)

Any change to categories, descriptions, or the skip rule belongs here only.
"""

from __future__ import annotations

# Canonical category names — these become the keys in the metric profile
# (e.g. category "error" → profile stores "error_query" and "error_metric")
METRIC_CATEGORIES = [
    "cpu",
    "memory",
    "latency",
    "error",
    "restarts",
    "consumer_active",
    "consumer_errors",
    "consumer_retries",
    "custom_business",
    "skip",
]

# Human-readable descriptions used in LLM prompts
METRIC_CATEGORY_DESCRIPTIONS = """\
- cpu: CPU usage seconds or cores (container_cpu_*, process_cpu_*)
- memory: memory bytes or working set (container_memory_*, heap_*, working_set_*)
- latency: request/response duration or histogram buckets (*_duration_*, *_latency_*, *_seconds_bucket)
- error: error or failure counts and rates (*_error*, *_failed*, http 5xx, grpc non-OK)
- restarts: pod or container restart counters (kube_pod_container_status_restarts_*)
- consumer_active: currently active message consumers or receivers (*_active_*, *_receive_active_*)
- consumer_errors: message processing failure rates (*_consume_error*, *_dead_letter_*)
- consumer_retries: message retry or redelivery counts (*_retry_*, *_redelivery_*)
- custom_business: application domain metrics that are NOT infrastructure
  (e.g. plans processed, items computed, queue depth specific to this service's domain)
- skip: infrastructure metadata, pod labels, pod info, pod status flags, network bytes,
  node metrics, debug counters — anything not useful for spotting a service incident"""

# Rule applied to both prompts for the skip/custom_business boundary
SKIP_RULE = (
    "When in doubt between custom_business and skip: if the metric name contains only "
    "generic Kubernetes/container words (pod, container, node, namespace, label, info, "
    "status, phase, owner, start_time) classify as skip."
)

# Pydantic Field description reused in both classifiers
CATEGORY_FIELD_DESCRIPTION = " | ".join(METRIC_CATEGORIES)

# Anomaly detection categories — subset used by _classify_range_keys.
# "error_rate" is an alias for "error" accepted by the range anomaly loop.
ANOMALY_CATEGORIES = [
    "cpu", "memory", "latency", "error", "error_rate",
    "restarts", "consumer_active", "consumer_errors", "consumer_retries",
    "skip",
]

# Minimal keyword heuristic fallback when LLM is unavailable.
# Order matters — more specific patterns first.
ANOMALY_HEURISTIC: list[tuple[str, str]] = [
    ("consumer_active", "consumer_active"),
    ("consumer_error",  "consumer_errors"),
    ("consumer_retr",   "consumer_retries"),
    ("memory",          "memory"),
    ("cpu",             "cpu"),
    ("restart",         "restarts"),
    ("latency",         "latency"),
    ("duration",        "latency"),
    ("error",           "error"),
]
