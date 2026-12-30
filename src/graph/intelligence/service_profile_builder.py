"""
Service Profile Builder
========================
Scans the service repo/config via GitLab tools to build a
service-specific dependency profile BEFORE evidence scoring.

No hardcoded assumptions:
- S3 is important only if THIS service uses S3
- Messaging is important only if THIS service consumes/produces messages
- DB is important only if THIS service writes to a DB

Output: ServiceCriticalityProfile stored in state["service_profiles"][service]
Cached by repo + branch so we don't rescan every investigation.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Literal

from src.common.logger import get_logger

logger = get_logger()

# ── Types ─────────────────────────────────────────────────────────────────────

ServiceRole = Literal[
    "api_server", "worker_consumer", "scheduler", "client_library",
    "batch_processor", "gateway", "unknown",
]

Criticality = Literal["high", "medium", "low", "not_used"]

# ── Dependency detection patterns ─────────────────────────────────────────────
# Each entry: code_patterns, config_patterns, high_criticality_patterns
# Matched against lowercased combined text from repo scan.

_DEP_PATTERNS: dict[str, dict] = {
    "s3": {
        "code": ["s3client", "amazons3", "awss3", "boto3", "getobject", "putobject",
                 "s3bucket", "blobstorage", "azureblob", "gcs", "storage.client",
                 "cloud storage", "artifactreader", "artifactwriter", "s3.get", "s3.put"],
        "config": ["s3_bucket", "aws_s3", "blob_container", "gcs_bucket",
                   "storage_bucket", "s3_endpoint", "artifact_bucket"],
        "high": ["getobject", "download", "artifact", "s3client.get",
                 "artifactreader", "readartifact", "fetchartifact"],
    },
    "postgres": {
        "code": ["npgsql", "postgresql", "postgres", "dbcontext", "entityframework",
                 "sqlconnection", "psycopg", "asyncpg", "pg.connect", "dbcommand",
                 "dbconnection", "repository", "migration", "savechanges"],
        "config": ["postgres_host", "database_url", "db_host", "connection_string",
                   "pg_host", "postgresql_url", "connectionstrings"],
        "high": ["dbcontext", "entityframework", "npgsql", "dbcommand", "transaction",
                 "savechanges", "executereader", "adddbcontext", "onmodelcreating"],
    },
    "messaging": {
        "code": ["consumer", "producer", "subscribe", "publish", "messagebus",
                 "eventbus", "channel.consume", "channel.publish", "kafka",
                 "sqs", "pubsub", "nats", "servicebus", "masstransit",
                 "rabbitmq", "iconsumer", "iproducer", "consumecontext",
                 "ihostedservice", "backgroundservice"],
        "config": ["queue_url", "broker_url", "kafka_bootstrap", "sqs_queue",
                   "pubsub_topic", "servicebus_connection", "amqp_url",
                   "rabbitmq_host", "rabbitmq_url"],
        "high": ["iconsumer", "consumecontext", "channel.consume",
                 "masstransit", "ihostedservice", "backgroundservice",
                 "addmasstransit", "addconsumer"],
    },
    "redis": {
        "code": ["redis", "stackexchange.redis", "ioredis", "redisclient",
                 "cache.get", "cache.set", "distributed cache", "icache",
                 "idistributedcache"],
        "config": ["redis_url", "redis_host", "cache_url", "redis_connection",
                   "redis_endpoint"],
        "high": ["idistributedcache", "distributed cache", "session", "rate limit",
                 "stackexchange.redis", "connectionmultiplexer"],
    },
    "grpc": {
        "code": ["grpc", "protobuf", ".proto", "grpcchannel", "grpcclient",
                 "grpcserver", "stub.", "addgrpc", "mapgrpcservice",
                 "grpc.server", "grpc.channel"],
        "config": ["grpc_endpoint", "grpc_host", "grpc_port", "grpc_address"],
        "high": ["grpcserver", "addgrpc", "mapgrpcservice", "grpc.server",
                 "grpcservicebase"],
    },
    "http": {
        "code": ["httpclient", "httpx", "requests.get", "requests.post",
                 "fetch(", "axios", "resttemplate", "webclient", "http.get",
                 "ihttpclientfactory"],
        "config": ["api_url", "service_url", "base_url", "endpoint_url",
                   "downstream_url"],
        "high": ["ihttpclientfactory", "httpclient", "webclient", "resttemplate"],
    },
    "memory_intensive": {
        "code": ["tolist()", "toarray()", ".all()", "fetchall", "loadall",
                 "select all", "load into memory", "in-memory processing",
                 "list<", "dictionary<", "hashmap", "arraylist"],
        "config": ["memory_limit", "heap_size", "max_memory", "jvm_heap"],
        "high": ["tolist()", "toarray()", "fetchall", "loadall",
                 "load into memory", ".all()"],
    },
}

# ── Role detection patterns ───────────────────────────────────────────────────

_ROLE_PATTERNS: dict[ServiceRole, list[str]] = {
    "worker_consumer": ["iconsumer", "consumecontext", "ihostedservice",
                        "backgroundservice", "addconsumer", "channel.consume",
                        "worker", "consumer", "processor", "handler"],
    "api_server": ["controller", "endpoint", "route", "addcontrollers",
                   "mapcontrollers", "grpcserver", "addgrpc", "mapgrpcservice",
                   "app.run", "webapplication"],
    "scheduler": ["cron", "quartz", "hangfire", "scheduler", "recurring",
                  "itimer", "timer", "schedule"],
    "batch_processor": ["batch", "bulkinsert", "bulkupdate", "batchprocessor",
                        "chunkprocessor", "pagesize"],
    "gateway": ["gateway", "proxy", "reverseproxy", "ocelot", "envoy",
                "nginx", "loadbalancer"],
    "client_library": ["client", "sdk", "library", "shared", "nuget",
                       "package", "lib"],
}

# ── Profile cache ─────────────────────────────────────────────────────────────

_profile_cache: dict[str, dict] = {}


# ── Public API ────────────────────────────────────────────────────────────────

def build_service_profile_from_repo(
    service_name: str,
    gitlab_name: str = "",
    repo_url: str = "",
    namespace: str = "",
) -> dict:
    """
    Scan the service repo via GitLab tools and build a dependency profile.
    Uses lightweight TOC + targeted code searches — no full file downloads.

    Returns ServiceCriticalityProfile dict.
    """
    cache_key = _cache_key(service_name, gitlab_name, repo_url)
    if cache_key in _profile_cache:
        logger.info(f"[service_profile] cache_hit service={service_name}")
        return _profile_cache[cache_key]

    # ── Fast path: use cached service_profiler markdown as corpus ──────────────
    # If service_profiler.py already built profiles (product.md, tech.md, structure.md),
    # use their content as corpus instead of expensive GitLab API calls (~61s saved).
    # Try both service_name (canonical/K8s name like "order-service") and
    # gitlab_name (repo map key like "planoutcomereporting") since CI builds cache
    # under gitlab_name but runtime resolves canonical_service_name.
    cached_profile = _try_cached_profiler_corpus(service_name)
    if not cached_profile and gitlab_name and gitlab_name != service_name:
        cached_profile = _try_cached_profiler_corpus(gitlab_name)
    if cached_profile:
        _profile_cache[cache_key] = cached_profile
        logger.info(
            f"[service_profile] FAST from cached profiler service={service_name} "
            f"role={cached_profile['role']} "
            f"deps={[(k, v['criticality']) for k, v in cached_profile['critical_dependencies'].items() if v['criticality'] != 'not_used']}"
        )
        return cached_profile

    logger.info(f"[service_profile] building service={service_name} repo={gitlab_name or repo_url}")

    corpus = _fetch_repo_corpus(gitlab_name or service_name)
    profile = _build_profile_from_corpus(service_name, corpus)

    _profile_cache[cache_key] = profile
    logger.info(
        f"[service_profile] built service={service_name} role={profile['role']} "
        f"deps={[(k, v['criticality']) for k, v in profile['critical_dependencies'].items() if v['criticality'] != 'not_used']}"
    )

    # Persist to disk so subsequent runs skip the expensive GitLab scan.
    # This creates _meta.json + a corpus.txt that _try_cached_profiler_corpus can use.
    _persist_profile_to_cache(service_name, gitlab_name, profile, corpus)

    return profile


def build_service_profile_from_state(service_name: str, state: dict) -> dict:
    """
    Build profile from evidence already in state (code_findings, k8s_findings, gcp logs).
    Used as fallback when repo scan is not available or as enrichment after code_node runs.
    """
    corpus = _build_corpus_from_state(state)
    return _build_profile_from_corpus(service_name, corpus)


def merge_profiles(repo_profile: dict, state_profile: dict) -> dict:
    """
    Merge repo-derived profile with state-derived profile.
    Repo profile takes precedence; state profile fills gaps.
    """
    if not repo_profile:
        return state_profile
    if not state_profile:
        return repo_profile

    merged_deps = {}
    repo_deps = repo_profile.get("critical_dependencies", {})
    state_deps = state_profile.get("critical_dependencies", {})

    all_deps = set(repo_deps) | set(state_deps)
    _rank = {"high": 3, "medium": 2, "low": 1, "not_used": 0}

    for dep in all_deps:
        r = repo_deps.get(dep, {})
        s = state_deps.get(dep, {})
        # Take the higher criticality between the two
        r_level = _rank.get(r.get("criticality", "not_used"), 0)
        s_level = _rank.get(s.get("criticality", "not_used"), 0)
        if r_level >= s_level:
            merged_deps[dep] = r
        else:
            merged_deps[dep] = s

    return {
        "service": repo_profile.get("service") or state_profile.get("service"),
        "role": repo_profile.get("role") or state_profile.get("role", "unknown"),
        "critical_dependencies": merged_deps,
        "source": "merged",
    }


def get_criticality_multiplier(profile: dict, failure_category: str) -> tuple[float, str]:
    """
    Return (multiplier, reason) for a failure category given a service profile.
    Replaces the global hardcoded multipliers in service_criticality.py.
    """
    from src.graph.intelligence.service_criticality import (
        CATEGORY_TO_DEPENDENCY, CRITICALITY_MULTIPLIERS, NONE,
    )

    if not profile or not isinstance(profile, dict):
        return 1.0, "no_profile"

    dep = CATEGORY_TO_DEPENDENCY.get(failure_category)
    if not dep:
        return 1.0, f"no_dep_mapping:{failure_category}"

    # Map service_criticality dep names to profile dep names
    _dep_alias = {
        "s3": "s3",
        "postgres": "postgres",
        "queue": "messaging",
        "redis": "redis",
        "grpc": "grpc",
        "http": "http",
        "memory": "memory_intensive",
    }
    profile_dep = _dep_alias.get(dep, dep)
    dep_info = profile.get("critical_dependencies", {}).get(profile_dep, {})
    criticality = dep_info.get("criticality", NONE)

    # OOM/RESOURCE_EXHAUSTION: if service is a worker_consumer or uses postgres/messaging
    # heavily (large data loads), boost even if memory_intensive not explicitly detected
    if not dep_info.get("used") and failure_category in ("RESOURCE_EXHAUSTION", "PROCESS_CRASH"):
        role = profile.get("role", "")
        deps = profile.get("critical_dependencies", {})
        if role == "worker_consumer" or deps.get("messaging", {}).get("criticality") == "high":
            criticality = "medium"  # worker consumers are OOM-prone
        elif deps.get("postgres", {}).get("criticality") == "high":
            criticality = "medium"  # DB-heavy services load large result sets

    # Contradiction penalty: if the profile explicitly says a dependency is NOT used
    # but the signal claims that dependency is the root cause, apply a penalty.
    # E.g. profile says s3=not_used but signal is EXTERNAL_ARTIFACT_MISSING(s3)
    # This prevents phantom signals from dominating when the service doesn't use that dep.
    if dep_info.get("criticality") == "not_used" and not dep_info.get("used"):
        # Only penalise if the profile has SOME detected deps (profile isn't totally empty)
        has_any_used = any(
            v.get("used") for v in profile.get("critical_dependencies", {}).values()
        )
        if has_any_used and failure_category not in ("RESOURCE_EXHAUSTION", "PROCESS_CRASH"):
            criticality = "not_used"
            multiplier = 0.6  # penalty: profile says this dep isn't used
            reason = f"{profile_dep}=not_used_penalty"
            logger.info(
                f"[criticality_score] CONTRADICTION signal={failure_category} "
                f"dep={profile_dep} profile_says=not_used -> penalty=0.6"
            )
            return multiplier, reason

    multiplier = CRITICALITY_MULTIPLIERS.get(criticality, 1.0)
    reason = dep_info.get("reason", f"{profile_dep}={criticality}")

    logger.info(
        f"[criticality_score] signal={failure_category} dep={profile_dep} "
        f"criticality={criticality} multiplier={multiplier} reason={reason}"
    )
    return multiplier, reason


# ── Fast-path: cached profiler ────────────────────────────────────────────────

def _try_cached_profiler_corpus(service_name: str) -> dict | None:
    """
    If service_profiler.py already generated markdown profiles for this service,
    use their content as a corpus for dependency detection.
    This avoids the expensive GitLab API calls (TOC + 10 code searches = ~61s).
    Returns a full profile dict or None if no cached profiles exist.
    """
    from pathlib import Path

    svc_dir = Path("cache/service_profiles") / service_name
    if not svc_dir.exists():
        return None

    meta_path = svc_dir / "_meta.json"
    if not meta_path.exists():
        return None

    # Read all markdown files into a combined corpus
    parts: list[str] = []
    for filename in ("product.md", "tech.md", "structure.md"):
        fpath = svc_dir / filename
        if fpath.exists():
            try:
                parts.append(fpath.read_text(encoding="utf-8"))
            except Exception:
                pass

    if not parts:
        return None

    corpus = " ".join(parts).lower()

    # Build profile from the cached markdown corpus
    profile = _build_profile_from_corpus(service_name, corpus)
    profile["source"] = "cached_profiler"

    logger.info(f"[service_profile] used cached profiler corpus for {service_name} (skipped GitLab API)")
    return profile


def _persist_profile_to_cache(service_name: str, gitlab_name: str, profile: dict, corpus: str) -> None:
    """
    Persist the profile builder result to disk so subsequent runs skip the GitLab scan.
    Writes _meta.json (required by _try_cached_profiler_corpus) and a synthetic
    tech.md containing the corpus text so the fast path works on next run.
    Saves under both service_name and gitlab_name if they differ.
    """
    from pathlib import Path
    import json
    from datetime import datetime, timezone

    cache_dir = Path("cache/service_profiles")

    # Determine which name to save under — prefer gitlab_name (matches CI convention)
    save_name = gitlab_name or service_name

    svc_dir = cache_dir / save_name
    svc_dir.mkdir(parents=True, exist_ok=True)

    # Only write if _meta.json doesn't already exist (don't overwrite real profiler output)
    meta_path = svc_dir / "_meta.json"
    if meta_path.exists():
        return

    try:
        # Write a synthetic tech.md from the corpus (contains all dependency signals)
        tech_content = f"# {service_name} — Tech Stack (auto-generated from repo scan)\n\n{corpus[:8000]}"
        (svc_dir / "tech.md").write_text(tech_content, encoding="utf-8")

        # Write _meta.json so _try_cached_profiler_corpus recognizes this as valid cache
        meta = {
            "service_name": service_name,
            "gitlab_name": gitlab_name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "source": "service_profile_builder_auto",
            "profile": profile,
            "files": ["tech.md"],
        }
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        logger.info(f"[service_profile] persisted to cache: {svc_dir}")
    except Exception as e:
        logger.debug(f"[service_profile] cache persist failed (non-critical): {e}")


# ── Corpus builders ───────────────────────────────────────────────────────────

def _fetch_repo_corpus(gitlab_name: str) -> str:
    """
    Fetch lightweight repo signals via GitLab tools.
    TOC + targeted searches for each dependency category.
    Never downloads full files.
    """
    parts: list[str] = []

    # TOC — file tree reveals tech stack (e.g. .proto files, Consumers/, DbContext.cs)
    toc_text = ""
    try:
        from src.integrations.gitlab.gitlab import get_service_toc
        toc = get_service_toc.invoke({"service_name": gitlab_name})
        if toc:
            toc_text = str(toc)[:3000]
            parts.append(toc_text)
            logger.info(f"[service_profile] toc fetched service={gitlab_name} len={len(str(toc))}")
    except Exception as e:
        logger.warning(f"[service_profile] toc_failed service={gitlab_name}: {e}")

    # Targeted code searches — one per dependency category
    _search_terms = [
        "consumer", "DbContext", "S3Client", "MassTransit", "RabbitMQ",
        "Redis", "grpc", "HttpClient", "IHostedService", "ToList",
    ]
    try:
        from src.integrations.gitlab.gitlab import search_service_code
        seen_results: set[str] = set()
        for term in _search_terms:
            try:
                result = search_service_code.invoke({
                    "service_name": gitlab_name,
                    "query": term,
                })
                text = str(result or "")
                if text and "no relevant" not in text.lower() and "could not" not in text.lower():
                    # Dedup: skip if this result is identical to TOC or a previous result
                    # (some GitLab integrations return TOC for all searches)
                    text_hash = text[:500]
                    if text_hash == toc_text[:500] or text_hash in seen_results:
                        logger.info(f"[service_profile] search term={term} SKIPPED (duplicate of TOC/previous)")
                        continue
                    seen_results.add(text_hash)
                    parts.append(text[:1500])
                    logger.info(f"[service_profile] search term={term} hits={len(text)}")
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"[service_profile] code_search_failed service={gitlab_name}: {e}")

    return " ".join(parts).lower()


def _build_corpus_from_state(state: dict) -> str:
    """Build corpus from evidence already in state."""
    parts: list[str] = []

    code = state.get("code_findings") or {}
    for key in ("service_structure_summary", "service_toc_summary", "cicd_toc_summary"):
        if code.get(key):
            parts.append(str(code[key])[:2000])
    for result in (code.get("code_search") or {}).values():
        parts.append(str(result)[:1500])
    for diff in (code.get("mr_diffs") or []):
        parts.append(str(diff.get("diff_excerpt", ""))[:800])

    k8s = state.get("k8s_findings") or {}
    parts.append(str(k8s.get("summary", ""))[:1500])

    gcp = state.get("raw_gcp_evidence") or {}
    parts.append(str(gcp.get("error_logs", ""))[:2000])

    return " ".join(parts).lower()


# ── Profile builder ───────────────────────────────────────────────────────────

def _build_profile_from_corpus(service_name: str, corpus: str) -> dict:
    """Build profile dict from lowercased text corpus."""
    deps: dict[str, dict] = {}

    for dep, patterns in _DEP_PATTERNS.items():
        criticality, evidence, reason = _detect_dep(dep, patterns, corpus)
        deps[dep] = {
            "used": criticality != "not_used",
            "criticality": criticality,
            "evidence": evidence,
            "reason": reason,
        }
        if criticality != "not_used":
            logger.info(
                f"[service_profile] dependency={dep} used=true "
                f"criticality={criticality} reason={reason}"
            )

    role = _detect_role(corpus)
    logger.info(f"[service_profile] role={role} service={service_name}")

    return {
        "service": service_name,
        "role": role,
        "critical_dependencies": deps,
        "source": "repo_scan",
    }


def _detect_dep(dep: str, patterns: dict, corpus: str) -> tuple[str, list[str], str]:
    """Returns (criticality, evidence_list, reason)."""
    code_hits = [p for p in patterns.get("code", []) if p in corpus]
    config_hits = [p for p in patterns.get("config", []) if p in corpus]
    high_hits = [p for p in patterns.get("high", []) if p in corpus]

    if not code_hits and not config_hits:
        return "not_used", [], f"no {dep} usage detected"

    evidence = (high_hits or code_hits or config_hits)[:3]

    if high_hits:
        return "high", evidence, f"critical {dep} usage: {high_hits[0]}"
    if code_hits and config_hits:
        return "high", evidence, f"{dep} in both code ({code_hits[0]}) and config ({config_hits[0]})"
    if code_hits:
        return "medium", evidence, f"{dep} used in code: {code_hits[0]}"
    return "low", evidence, f"{dep} referenced in config only: {config_hits[0]}"


def _detect_role(corpus: str) -> ServiceRole:
    """Detect service role from corpus."""
    scores: dict[ServiceRole, int] = {}
    for role, patterns in _ROLE_PATTERNS.items():
        hits = sum(1 for p in patterns if p in corpus)
        if hits:
            scores[role] = hits

    if not scores:
        return "unknown"

    # worker_consumer beats api_server if both score equally
    top_role = max(scores, key=lambda r: (scores[r], r == "worker_consumer"))

    # Guard: a service with multiple component types (api + worker/compute + query)
    # is never "just" a client_library. client_library patterns match broadly
    # ("client", "shared", "lib") but a multi-component service has real deployments.
    if top_role == "client_library":
        # If worker_consumer or api_server also scored, prefer those
        non_library = {
            r: s for r, s in scores.items()
            if r != "client_library" and s > 0
        }
        if non_library:
            top_role = max(non_library, key=lambda r: (non_library[r], r == "worker_consumer"))
            logger.info(
                f"[service_profile] role override: client_library -> {top_role} "
                f"(multi-role service detected)"
            )

    return top_role


def _cache_key(service_name: str, gitlab_name: str, repo_url: str) -> str:
    raw = f"{service_name}:{gitlab_name}:{repo_url}"
    return hashlib.md5(raw.encode()).hexdigest()[:16]


def clear_profile_cache() -> None:
    _profile_cache.clear()



# Service-aware signal weights


def get_service_signal_weights(profile: dict) -> dict[str, float]:
    """
    Return service-specific signal weights derived from the dependency profile.

    No hardcoded signal-to-weight mappings. Derives weights directly from
    which dependencies this service uses and their criticality level.
    Higher criticality = higher weight for that dependency domain.

    Used by T0 detector and evidence scoring.
    """
    weights: dict[str, float] = {}
    _SCALE = {"high": 0.95, "medium": 0.75, "low": 0.50}

    deps = profile.get("critical_dependencies", {})
    for dep, dep_info in deps.items():
        if not dep_info.get("used"):
            continue
        criticality = dep_info.get("criticality", "low")
        weights[dep] = _SCALE.get(criticality, 0.50)

    return weights
