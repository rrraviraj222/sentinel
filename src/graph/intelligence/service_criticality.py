"""
Service Criticality Profile
=============================
Infers which dependencies are critical for a specific service
by scanning code findings, config, and deployment evidence already in state.

No new API calls — uses evidence already collected by agents.

Profile format:
{
    "service": "...",
    "critical_dependencies": {
        "s3":       {"criticality": "high|medium|low|none", "reason": "..."},
        "postgres":  {"criticality": "high|medium|low|none", "reason": "..."},
        "queue":     {"criticality": "high|medium|low|none", "reason": "..."},
        "redis":     {"criticality": "high|medium|low|none", "reason": "..."},
        "grpc":      {"criticality": "high|medium|low|none", "reason": "..."},
        "http":      {"criticality": "high|medium|low|none", "reason": "..."},
        "memory":    {"criticality": "high|medium|low|none", "reason": "..."},
    }
}

Criticality multipliers applied to failure_score:
    high   = 1.8
    medium = 1.2
    low    = 0.8
    none   = 0.5  (service doesn't use this dependency)
"""

from __future__ import annotations
from src.common.logger import get_logger

logger = get_logger()

# ── Criticality levels and multipliers ───────────────────────────────────────

HIGH   = "high"
MEDIUM = "medium"
LOW    = "low"
NONE   = "none"

CRITICALITY_MULTIPLIERS = {
    HIGH:   1.8,
    MEDIUM: 1.2,
    LOW:    0.8,
    NONE:   0.5,
}

# ── Dependency detection patterns ────────────────────────────────────────────
# Maps dependency name -> (code patterns, config patterns, high_criticality_patterns)
# code patterns: found in source code / imports
# config patterns: found in env vars / helm values
# high_criticality_patterns: if these appear, criticality = high (not just medium)

_DEP_PATTERNS: dict[str, dict] = {
    "s3": {
        "code":   ["s3client", "amazons3", "awss3", "boto3", "s3.get", "s3.put",
                   "getobject", "putobject", "s3bucket", "blobstorage", "azureblob",
                   "gcs", "storage.client", "cloud storage"],
        "config": ["s3_bucket", "aws_s3", "blob_container", "gcs_bucket",
                   "storage_bucket", "s3_endpoint"],
        "high":   ["s3.get", "getobject", "download", "artifact", "s3client.get",
                   "required", "critical path"],
    },
    "postgres": {
        "code":   ["npgsql", "postgresql", "postgres", "dbcontext", "entityframework",
                   "sqlconnection", "psycopg", "asyncpg", "pg.connect", "database.query",
                   "dbcommand", "dbconnection"],
        "config": ["postgres_host", "database_url", "db_host", "connection_string",
                   "pg_host", "postgresql_url"],
        "high":   ["dbcontext", "entityframework", "npgsql", "dbcommand", "transaction",
                   "savechanges", "executereader"],
    },
    "queue": {
        "code":   ["consumer", "producer", "subscribe", "publish", "queue",
                   "messagebus", "eventbus", "channel.consume", "channel.publish",
                   "kafka", "sqs", "pubsub", "nats", "servicebus"],
        "config": ["queue_url", "broker_url", "kafka_bootstrap", "sqs_queue",
                   "pubsub_topic", "servicebus_connection", "amqp_url"],
        "high":   ["consumer", "subscribe", "channel.consume", "messagebus.consume",
                   "ihostedservice", "backgroundservice"],
    },
    "redis": {
        "code":   ["redis", "stackexchange.redis", "ioredis", "redisclient",
                   "cache.get", "cache.set", "distributed cache", "icache"],
        "config": ["redis_url", "redis_host", "cache_url", "redis_connection"],
        "high":   ["distributed cache", "session", "rate limit", "lock", "mutex"],
    },
    "grpc": {
        "code":   ["grpc", "protobuf", "proto", ".proto", "grpcchannel",
                   "grpcclient", "grpcserver", "channel.connect", "stub."],
        "config": ["grpc_endpoint", "grpc_host", "grpc_port", "grpc_address"],
        "high":   ["grpcserver", "addgrpc", "mapgrpcservice", "grpc.server"],
    },
    "http": {
        "code":   ["httpclient", "httpx", "requests.get", "requests.post",
                   "fetch(", "axios", "resttemplate", "webclient", "http.get"],
        "config": ["api_url", "service_url", "base_url", "endpoint_url"],
        "high":   ["httpclient", "webclient", "resttemplate", "required endpoint"],
    },
    "memory": {
        "code":   ["list<", "dictionary<", "hashmap", "arraylist", "loadall",
                   "tolist()", "toarray()", "select(", ".all()", "fetchall",
                   "in-memory", "inmemory", "memorycache"],
        "config": ["memory_limit", "heap_size", "max_memory", "jvm_heap"],
        "high":   ["loadall", "tolist()", "toarray()", "fetchall", "select all",
                   "load into memory", "in-memory processing"],
    },
}

# ── Category to dependency mapping ────────────────────────────────────────────
# Maps failure_category -> which dependency it relates to

CATEGORY_TO_DEPENDENCY = {
    "EXTERNAL_ARTIFACT_MISSING": "s3",
    "DB_CONTENTION":             "postgres",
    "DATA_VOLUME_GROWTH":        "postgres",
    "STATE_CORRUPTION":          "postgres",
    "CONSUMER_DEATH":            "queue",
    "BACKPRESSURE":              "queue",
    "RETRY_STORM":               "queue",
    "TIMEOUT_AMPLIFICATION":     "grpc",
    "DEPENDENCY_UNAVAILABLE":    "http",
    "RESOURCE_EXHAUSTION":       "memory",
    "PROCESS_CRASH":             "memory",
}


# ── Profile builder ───────────────────────────────────────────────────────────

def build_service_profile(service: str, state: dict) -> dict:
    """
    Build a criticality profile for a service from evidence already in state.
    No new API calls — scans code_findings, k8s_findings, raw_gcp_evidence.

    Returns:
    {
        "service": str,
        "critical_dependencies": {dep: {"criticality": str, "reason": str}},
        "source": "code|config|inferred",
    }
    """
    profile: dict[str, dict] = {}

    # Collect all text evidence from state
    text_corpus = _build_corpus(state)

    for dep, patterns in _DEP_PATTERNS.items():
        criticality, reason = _detect_dependency(dep, patterns, text_corpus)
        profile[dep] = {"criticality": criticality, "reason": reason}

    logger.info(
        f"[service_profile] service={service} "
        f"dependencies={[(k, v['criticality']) for k, v in profile.items() if v['criticality'] != NONE]}"
    )

    return {
        "service": service,
        "critical_dependencies": profile,
        "source": "code_scan",
    }


def _build_corpus(state: dict) -> str:
    """Collect all text from code/config evidence in state."""
    parts = []

    # Code findings
    code = state.get("code_findings") or {}
    for key in ("service_structure_summary", "service_toc_summary", "cicd_toc_summary"):
        if code.get(key):
            parts.append(str(code[key]))
    for q, result in (code.get("code_search") or {}).items():
        parts.append(str(result)[:2000])
    for diff in (code.get("mr_diffs") or []):
        parts.append(str(diff.get("diff_excerpt", ""))[:1000])
    if code.get("cicd_namespace_config"):
        for v in code["cicd_namespace_config"].values():
            parts.append(str(v)[:1000])

    # K8s findings — env vars, config maps
    k8s = state.get("k8s_findings") or {}
    parts.append(str(k8s.get("summary", ""))[:2000])
    parts.append(str(k8s.get("suspected_root_cause", ""))[:500])

    # GCP evidence — error logs contain dependency names
    gcp = state.get("raw_gcp_evidence") or {}
    parts.append(str(gcp.get("error_logs", ""))[:3000])

    return " ".join(parts).lower()


def _detect_dependency(dep: str, patterns: dict, corpus: str) -> tuple[str, str]:
    """
    Detect if a dependency is used and how critically.
    Returns (criticality, reason).
    """
    code_patterns   = patterns.get("code", [])
    config_patterns = patterns.get("config", [])
    high_patterns   = patterns.get("high", [])

    code_hits   = [p for p in code_patterns   if p in corpus]
    config_hits = [p for p in config_patterns if p in corpus]
    high_hits   = [p for p in high_patterns   if p in corpus]

    if not code_hits and not config_hits:
        return NONE, f"no {dep} usage detected in code or config"

    if high_hits:
        return HIGH, f"critical {dep} usage: {high_hits[0]}"

    if code_hits and config_hits:
        return HIGH, f"{dep} in both code ({code_hits[0]}) and config ({config_hits[0]})"

    if code_hits:
        return MEDIUM, f"{dep} used in code: {code_hits[0]}"

    return LOW, f"{dep} referenced in config only: {config_hits[0]}"


# ── Score adjustment ──────────────────────────────────────────────────────────

def apply_criticality_multiplier(
    evidence: dict,
    profile: dict,
) -> dict:
    """
    Apply criticality multiplier to a classified evidence item.

    final_score = failure_score * criticality_multiplier

    Returns evidence dict with added fields:
    - criticality_multiplier
    - criticality_adjusted_score
    - criticality_reason
    """
    evidence = dict(evidence)
    failure_cat = evidence.get("failure_category", "")
    failure_score = float(evidence.get("failure_score", 0.0) or 0.0)

    if not failure_cat or not profile:
        evidence["criticality_multiplier"] = 1.0
        evidence["criticality_adjusted_score"] = failure_score
        evidence["criticality_reason"] = "no_profile"
        return evidence

    dep = CATEGORY_TO_DEPENDENCY.get(failure_cat)
    deps = profile.get("critical_dependencies", {})

    if not dep or dep not in deps:
        # Unknown dependency mapping — use neutral multiplier
        multiplier = 1.0
        reason = f"no_dependency_mapping_for:{failure_cat}"
    else:
        dep_info = deps[dep]
        criticality = dep_info.get("criticality", NONE)
        multiplier = CRITICALITY_MULTIPLIERS.get(criticality, 1.0)
        reason = f"{dep}={criticality}: {dep_info.get('reason', '')}"

    adjusted = round(min(1.0, failure_score * multiplier), 3)

    logger.info(
        f"[criticality_score] signal={failure_cat} "
        f"dep={dep} criticality={deps.get(dep, {}).get('criticality', 'unknown')} "
        f"multiplier={multiplier} "
        f"score={failure_score:.3f}->{adjusted:.3f}"
    )

    evidence["criticality_multiplier"] = multiplier
    evidence["criticality_adjusted_score"] = adjusted
    evidence["criticality_reason"] = reason
    return evidence


def apply_criticality_to_batch(
    classified_evidence: list[dict],
    profile: dict,
) -> list[dict]:
    """Apply criticality multipliers to all evidence items."""
    if not profile:
        return classified_evidence
    return [apply_criticality_multiplier(item, profile) for item in classified_evidence]


# ── Profile cache (per investigation) ────────────────────────────────────────

_profile_cache: dict[str, dict] = {}


def get_or_build_profile(service: str, state: dict) -> dict:
    """
    Return cached profile or build a new one.
    Prefers repo-derived profile from service_profiles[service] if available.
    Falls back to scanning state evidence.
    Cache key includes investigation_id so profiles don't leak between sessions.
    """
    # Prefer repo-derived profile already built by service_profile_node
    service_profiles = state.get("service_profiles") or {}
    if service in service_profiles:
        return service_profiles[service]

    investigation_id = state.get("investigation_id", "default")
    cache_key = f"{investigation_id}:{service}"
    if cache_key in _profile_cache:
        return _profile_cache[cache_key]
    profile = build_service_profile(service, state)
    _profile_cache[cache_key] = profile
    return profile


def clear_profile_cache() -> None:
    """Clear cache between investigations."""
    _profile_cache.clear()
