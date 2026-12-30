"""
Service Registry — single source of truth for service name mapping across systems.

Each service has one row:
    canonical           → k8s deployment name (app.kubernetes.io/name)
    k8s_and_prometheus  → same as canonical (both use app.kubernetes.io/name)
    gcp                 → list of OTel service.name values seen in traces
    gitlab_service      → GitLab source code repo name
    gitlab_cicd         → GitLab CI/CD repo name (Helm values, resource limits)
    namespace           → K8s namespace
    resolved_by         → "kubectl+llm" | "llm" | "manual"
    confirmed           → True once a real investigation used this row successfully

Build flow (triggered on namespace select, background thread):
    1. kubectl get deployments -n <ns>  → canonical + k8s_and_prometheus
    2. service_repos.json freshness check → discover if stale
    3. ONE LLM call: k8s names + gitlab repo list → full mapping table
    4. Save to cache/service_registry.json[namespace]

Resolve flow (every investigation):
    resolve("scheduler-production", "production")
        → scan gcp[] column → hit → return row
        → scan k8s_and_prometheus → hit → return row
        → scan gitlab_service / gitlab_cicd → hit → return row
        → LLM picks best row → save gcp entry → return row
"""

from __future__ import annotations

import json
import threading
import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

_log = logging.getLogger("service_registry")

_REGISTRY_FILE = Path("data/service_registry.json")
_REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)

_FRESHNESS_HOURS = 24
_lock = threading.Lock()


# ── Load / Save ──────────────────────────────────────────────────────────────

def _load() -> dict:
    if not _REGISTRY_FILE.exists():
        return {}
    try:
        return json.loads(_REGISTRY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(data: dict) -> None:
    with _lock:
        _REGISTRY_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_fresh(built_at: str | None) -> bool:
    if not built_at:
        return False
    try:
        dt = datetime.fromisoformat(built_at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt).total_seconds() < _FRESHNESS_HOURS * 3600
    except Exception:
        return False


# ── Phase 1: kubectl deployments ─────────────────────────────────────────────

# Deployments to exclude from registry — loaded from config/registry_exclude.json
_INFRA_DEPLOYMENTS: set[str] = set()


def _load_infra_exclusions() -> set[str]:
    global _INFRA_DEPLOYMENTS
    if not _INFRA_DEPLOYMENTS:
        path = Path(__file__).resolve().parents[2] / "config" / "registry_exclude.json"
        try:
            _INFRA_DEPLOYMENTS = set(json.loads(path.read_text(encoding="utf-8")).get("exclude", []))
        except Exception:
            _INFRA_DEPLOYMENTS = set()
    return _INFRA_DEPLOYMENTS


def _fetch_k8s_deployments(namespace: str) -> list[dict]:
    """Returns list of {canonical, k8s_and_prometheus, labels} from kubectl."""
    try:
        from src.integrations.kubernetes.kubernetes import _get_apps
        result = _get_apps().list_namespaced_deployment(namespace=namespace)
        rows = []
        for dep in result.items:
            labels = dep.metadata.labels or {}
            k8s_name = (
                labels.get("app.kubernetes.io/name")
                or labels.get("app")
                or dep.metadata.name
            )
            if k8s_name in _load_infra_exclusions():
                continue
            rows.append({
                "canonical":          k8s_name,
                "k8s_and_prometheus": k8s_name,
                "deployment_name":    dep.metadata.name,
                "labels":             labels,
            })
        _log.info(f"kubectl: found {len(rows)} deployments in {namespace}")
        return rows
    except Exception as e:
        _log.warning(f"kubectl deployments failed: {e}")
        return []


# ── Phase 2: GitLab repo freshness ───────────────────────────────────────────

def _ensure_gitlab_repos_fresh() -> list[str]:
    """Returns list of repo names from service_repos.json, refreshing if stale."""
    try:
        from src.integrations.gitlab.gitlab import (
            _load_service_map, _discover_group_repos, add_service_repo,
            _get_all_group_urls,
        )

        svc_map = _load_service_map()

        # Check freshness via _last_discovered_at key
        registry = _load()
        last_discovered = registry.get("_gitlab_discovered_at")
        if not _is_fresh(last_discovered) or not svc_map:
            _log.info("GitLab repos stale or empty — discovering from all configured groups...")
            # Scan ALL configured GitLab groups (not just the default one)
            for group_url in _get_all_group_urls():
                _log.info(f"  Scanning group: {group_url}")
                projects = _discover_group_repos(group_url)
                for proj in projects:
                    name = proj.get("path", proj.get("name", ""))
                    web_url = proj.get("web_url", "")
                    branch = proj.get("default_branch", "main")
                    if name and web_url and name not in svc_map:
                        add_service_repo(name, web_url, branch=branch)
                _log.info(f"  Found {len(projects)} repos in {group_url}")
            # Save discovery timestamp
            registry["_gitlab_discovered_at"] = _now_iso()
            _save(registry)
            svc_map = _load_service_map()
            _log.info(f"GitLab discovery complete: {len(svc_map)} repos total")

        return list(svc_map.keys())
    except Exception as e:
        _log.warning(f"GitLab repo refresh failed: {e}")
        return []


# ── Phase 3: LLM mapping ─────────────────────────────────────────────────────

def _llm_map_services(k8s_names: list[str], gitlab_repos: list[str]) -> list[dict]:
    """
    Single LLM call: given k8s deployment names and gitlab repo names,
    return mapping table as JSON list.
    """
    try:
        from src.core.llm import invoke_bedrock_raw

        # Separate service repos from CI/CD repos heuristically
        cicd_suffixes = ("-ci", "-cd", "-deploy", "-infra", "-helm")
        service_repos = [r for r in gitlab_repos if not any(r.endswith(s) for s in cicd_suffixes)]
        cicd_repos    = [r for r in gitlab_repos if any(r.endswith(s) for s in cicd_suffixes)]

        prompt = f"""You are mapping Kubernetes deployment names to their GitLab repositories.

K8s deployment names (these are the canonical service names):
{json.dumps(k8s_names, indent=2)}

GitLab service repos (source code):
{json.dumps(service_repos, indent=2)}

GitLab CI/CD repos (Helm charts, deployment config):
{json.dumps(cicd_repos, indent=2)}

For each K8s deployment name, find the best matching gitlab_service repo and gitlab_cicd repo.
Use fuzzy name matching — e.g. "scheduler" matches "schedulering-service" and "schedulering-cd".

Return ONLY a JSON array, no explanation:
[
  {{
    "canonical": "scheduler",
    "gitlab_service": "schedulering-service",
    "gitlab_cicd": "schedulering-cd"
  }},
  ...
]

If no match found for a field, use null. Include ALL k8s names in the output."""

        raw = invoke_bedrock_raw(prompt, max_tokens=4000)

        # Extract JSON array
        import re
        m = re.search(r'\[.*\]', raw, re.DOTALL)
        if not m:
            _log.warning("LLM mapping returned no JSON array")
            return []
        mappings = json.loads(m.group())
        _log.info(f"LLM mapped {len(mappings)} services")
        return mappings
    except Exception as e:
        _log.warning(f"LLM mapping failed: {e}")
        return []


# ── Build registry ────────────────────────────────────────────────────────────

def build_registry(namespace: str, force: bool = False) -> dict:
    """
    Build service registry for a namespace.
    Skips if fresh unless force=True.
    Safe to call from background thread.
    """
    registry = _load()
    ns_data = registry.get(namespace, {})
    meta = ns_data.get("_meta", {})

    if not force and _is_fresh(meta.get("built_at")):
        _log.info(f"Registry fresh for {namespace} — skipping build")
        return ns_data

    _log.info(f"Building service registry for namespace={namespace}")

    # Phase 1: K8s deployments
    deployments = _fetch_k8s_deployments(namespace)
    if not deployments:
        _log.warning(f"No deployments found in {namespace} — registry build aborted")
        return ns_data

    k8s_names = [d["canonical"] for d in deployments]

    # Phase 2: GitLab repos
    gitlab_repos = _ensure_gitlab_repos_fresh()

    # Phase 3: LLM mapping
    mappings = _llm_map_services(k8s_names, gitlab_repos) if gitlab_repos else []
    mapping_index = {m["canonical"]: m for m in mappings}

    # Build rows
    services: dict[str, dict] = {}
    for dep in deployments:
        canonical = dep["canonical"]
        llm_match = mapping_index.get(canonical, {})
        existing  = ns_data.get("services", {}).get(canonical, {})

        services[canonical] = {
            "canonical":          canonical,
            "k8s_and_prometheus": dep["k8s_and_prometheus"],
            "gcp":                existing.get("gcp", []),
            "gitlab_service":     llm_match.get("gitlab_service") or existing.get("gitlab_service"),
            "gitlab_cicd":        llm_match.get("gitlab_cicd") or existing.get("gitlab_cicd"),
            "namespace":          namespace,
            "resolved_by":        "kubectl+llm",
            "confirmed":          existing.get("confirmed", False),
            # Intelligence fields — populated by enrich_observability()
            "observability":      existing.get("observability", {}),
            "runtime_profile":    existing.get("runtime_profile", {}),
            "k8s_containers":     existing.get("k8s_containers", []),
            # Component map — populated by _enrich_components() after build
            "components":         existing.get("components", {}),
        }

    ns_data = {
        "_meta": {
            "built_at":         _now_iso(),
            "namespace":        namespace,
            "deployment_count": len(services),
        },
        "services": services,
    }

    registry[namespace] = ns_data
    _save(registry)

    # Enrich gcp column from dependency map edges — bootstrap already ran so edges exist
    try:
        from src.integrations.knowledge_graph.dependency_map import load_map
        edges = load_map().get("edges", [])
        gcp_names = list({
            name
            for edge in edges
            for name in (edge.get("from", ""), edge.get("to", ""))
            if name and name != "unknown"
        })
        if gcp_names:
            enriched = enrich_gcp_names(gcp_names, namespace)
            _log.info(f"GCP enrichment after registry build: {enriched} names mapped")
    except Exception as e:
        _log.warning(f"GCP enrichment failed: {e}")

    _log.info(f"Registry built: {len(services)} services for {namespace}")

    # Trigger background component enrichment — non-blocking, doesn't slow registry build
    enrich_components_background(namespace)

    return ns_data


def build_registry_bq(namespace: str, days: int = 7) -> dict:
    """
    Build service registry entirely from BigQuery — no K8s API needed.

    Discovers all containers in the namespace from BQ logs, groups them into
    logical services using suffix stripping, and populates the registry with
    components + log counts.

    This is the BQ-native alternative to build_registry() for environments
    where K8s API is not accessible.
    """
    from src.core.config import GCP_PROJECTS, BQ_DATASET, BQ_TABLE
    from src.graph.intelligence.service_component_resolver import get_suffix_type_map
    from google.cloud import bigquery

    project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    if not project_id:
        _log.warning("build_registry_bq: no GCP project configured")
        return {}

    table_ref = f"`{project_id}.{BQ_DATASET}.{BQ_TABLE}`"
    client = bigquery.Client(project=project_id)

    _log.info(f"build_registry_bq: namespace={namespace} days={days}")

    # Query: all distinct containers in namespace with log counts
    sql = (
        f"SELECT\n"
        f"  JSON_VALUE(resource.labels, '$.container_name') AS container_name,\n"
        f"  COUNT(*) AS log_count\n"
        f"FROM {table_ref}\n"
        f"WHERE\n"
        f"  JSON_VALUE(resource.labels, '$.namespace_name') = '{namespace}'\n"
        f"  AND JSON_VALUE(resource.labels, '$.container_name') IS NOT NULL\n"
        f"  AND timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {days} DAY)\n"
        f"GROUP BY container_name\n"
        f"ORDER BY log_count DESC"
    )

    rows = list(client.query(sql).result())
    if not rows:
        _log.warning(f"build_registry_bq: no containers found in {namespace}")
        return {}

    # Filter out sidecars and infra containers
    skip_containers = {"linkerd-proxy", "istio-proxy", "vault-agent", "fluentd", "envoy"}
    containers = [
        {"name": row.container_name, "log_count": row.log_count}
        for row in rows
        if row.container_name and row.container_name not in skip_containers
    ]

    # Group containers into services by stripping known suffixes
    suffix_map = get_suffix_type_map()
    service_groups: dict[str, list[dict]] = {}  # base_service → [containers]

    for container in containers:
        name = container["name"]
        # Try to find base service by stripping suffixes
        base_service = name
        comp_type = "unknown"
        for suffix in sorted(suffix_map.keys(), key=len, reverse=True):
            if name.endswith(suffix):
                base_service = name[:-len(suffix)]
                comp_type = suffix_map[suffix]
                break

        container["type"] = comp_type
        container["base_service"] = base_service

        if base_service not in service_groups:
            service_groups[base_service] = []
        service_groups[base_service].append(container)

    # Load existing registry to preserve user edits
    registry = _load()
    existing_services = registry.get(namespace, {}).get("services", {})

    # Note: GCP/OTel service names are NOT available in BQ logs.
    # They only exist in Cloud Trace API. The gcp[] field will be populated by:
    #   - Step 4.5 (discover_gcp_names) when running in-cluster with Trace API access
    #   - Service Config UI (manual add with validation)
    # For the BQ-driven investigation pipeline, gcp names are not needed (uses container_name).

    # LLM GitLab mapping — match BQ-discovered services to GitLab repos
    gitlab_repos = _ensure_gitlab_repos_fresh()
    mapping_index: dict[str, dict] = {}
    if gitlab_repos:
        bq_service_names = list(service_groups.keys())
        mappings = _llm_map_services(bq_service_names, gitlab_repos)
        mapping_index = {m["canonical"]: m for m in mappings if m.get("canonical")}

    # Build service entries
    services: dict[str, dict] = {}
    for base_service, group_containers in service_groups.items():
        existing = existing_services.get(base_service, {})
        llm_match = mapping_index.get(base_service, {})

        # Build components map
        components: dict[str, dict] = {}
        for c in group_containers:
            components[c["name"]] = {
                "type": c["type"],
                "deployment": c["name"],
                "containers": [c["name"]],
                "repo_url": existing.get("components", {}).get(c["name"], {}).get("repo_url", ""),
                "gitlab_service": existing.get("components", {}).get(c["name"], {}).get("gitlab_service", ""),
                "confidence": 0.85,
                "match_reason": f"bq_discovery:log_count={c['log_count']}",
                "log_count_7d": c["log_count"],
            }

        services[base_service] = {
            "canonical": base_service,
            "k8s_and_prometheus": base_service,
            "gcp": existing.get("gcp", []),
            "gitlab_service": llm_match.get("gitlab_service") or existing.get("gitlab_service"),
            "gitlab_cicd": llm_match.get("gitlab_cicd") or existing.get("gitlab_cicd"),
            "namespace": namespace,
            "resolved_by": "bigquery",
            "confirmed": existing.get("confirmed", False),
            "observability": existing.get("observability", {}),
            "runtime_profile": existing.get("runtime_profile", {}),
            "k8s_containers": [],
            "components": components,
        }

    ns_data = {
        "_meta": {
            "built_at": _now_iso(),
            "namespace": namespace,
            "deployment_count": len(services),
            "source": "bigquery",
            "days_queried": days,
        },
        "services": services,
    }

    registry[namespace] = ns_data
    _save(registry)

    _log.info(f"build_registry_bq: built {len(services)} services from {len(containers)} containers")
    return ns_data


def enrich_components_background(namespace: str) -> None:
    """Fire-and-forget background component enrichment. Called automatically by build_registry."""
    t = threading.Thread(target=enrich_components, args=(namespace,), daemon=True)
    t.start()


def enrich_components(namespace: str) -> int:
    """
    Populate the components map for each service in the registry.
    Uses runtime inventory + service_component_resolver.
    Stores result under services[canonical]["components"].
    Returns count of services enriched.

    Called automatically at end of build_registry.
    Safe to call manually to refresh.
    """
    from src.graph.intelligence.runtime_inventory import get_namespace_inventory
    from src.graph.intelligence.service_component_resolver import resolve_service_components

    registry = _load()
    services = registry.get(namespace, {}).get("services", {})
    if not services:
        return 0

    try:
        inventory = get_namespace_inventory(namespace)
    except Exception as e:
        _log.warning(f"enrich_components: inventory fetch failed: {e}, trying BQ fallback")
        return enrich_components_bq(namespace)

    enriched = 0
    for canonical, row in services.items():
        try:
            resolution = resolve_service_components(
                service_name=canonical,
                namespace=namespace,
                inventory=inventory,
                registry_services=services,
            )
            # Fix #3: key by deployment name, never by type (avoids worker_compute collision)
            components_map: dict[str, dict] = {}
            for comp in resolution.get("components", []):
                comp_name = comp["name"]
                components_map[comp_name] = {
                    "type":          comp.get("type", "unknown"),
                    "deployment":    comp_name,
                    "containers":    comp.get("containers", [comp_name]),
                    "repo_url":      comp.get("repo_url", ""),
                    "gitlab_service": comp.get("gitlab_service", ""),
                    "confidence":    comp.get("confidence", 0.0),
                    "match_reason":  comp.get("match_reason", ""),
                }
            if components_map:
                row["components"] = components_map
                enriched += 1
        except Exception as e:
            _log.debug(f"enrich_components: {canonical}: {e}")

    if enriched:
        _save(registry)
        _log.info(f"enrich_components: enriched {enriched} services in {namespace}")

    return enriched


def discover_components_bq(service_name: str, namespace: str) -> dict:
    """
    Discover components for a service via BigQuery container_name DISTINCT query.

    This is a K8s-free alternative to enrich_components — works anywhere BQ is accessible.
    Queries: DISTINCT container_name WHERE container_name LIKE '{service_name}%'

    Returns:
        {
            "service": str,
            "containers": [{"name": str, "type": str, "log_count": int}],
            "total_logs": int,
            "discovered_at": str,
        }
    """
    from src.core.config import GCP_PROJECTS, BQ_DATASET, BQ_TABLE
    from src.graph.intelligence.service_component_resolver import get_suffix_type_map
    from google.cloud import bigquery
    from datetime import datetime, timezone

    project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    if not project_id:
        raise ValueError("No GCP project configured (GCP_PROJECTS)")

    table_ref = f"`{project_id}.{BQ_DATASET}.{BQ_TABLE}`"
    client = bigquery.Client(project=project_id)

    sql = (
        f"SELECT\n"
        f"  JSON_VALUE(resource.labels, '$.container_name') AS container_name,\n"
        f"  COUNT(*) AS log_count\n"
        f"FROM {table_ref}\n"
        f"WHERE\n"
        f"  JSON_VALUE(resource.labels, '$.namespace_name') = '{namespace}'\n"
        f"  AND JSON_VALUE(resource.labels, '$.container_name') LIKE '{service_name}%'\n"
        f"  AND timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)\n"
        f"GROUP BY container_name\n"
        f"ORDER BY log_count DESC"
    )

    rows = list(client.query(sql).result())

    suffix_map = get_suffix_type_map()
    containers = []
    total_logs = 0

    for row in rows:
        name = row.container_name
        count = row.log_count
        if not name:
            continue

        # Skip linkerd-proxy and istio-proxy sidecars
        if name in ("linkerd-proxy", "istio-proxy"):
            continue

        # Infer component type from suffix
        comp_type = "unknown"
        for suffix, ctype in sorted(suffix_map.items(), key=lambda x: len(x[0]), reverse=True):
            if name.endswith(suffix):
                comp_type = ctype
                break

        # If container name == service name exactly with no suffix, it's the main app
        if name == service_name:
            comp_type = comp_type if comp_type != "unknown" else "api"

        containers.append({
            "name": name,
            "type": comp_type,
            "log_count": count,
        })
        total_logs += count

    return {
        "service": service_name,
        "containers": containers,
        "total_logs": total_logs,
        "discovered_at": datetime.now(timezone.utc).isoformat(),
    }


def enrich_components_bq(namespace: str) -> int:
    """
    BQ-based component enrichment — fallback when K8s API is unreachable.
    Populates services[canonical]["components"] from BigQuery container_name data.
    Returns count of services enriched.
    """
    from src.graph.intelligence.service_component_resolver import get_suffix_type_map

    registry = _load()
    services = registry.get(namespace, {}).get("services", {})
    if not services:
        return 0

    suffix_map = get_suffix_type_map()
    enriched = 0

    for canonical, row in services.items():
        # Skip if already has components
        if row.get("components"):
            continue
        try:
            result = discover_components_bq(canonical, namespace)
            components_map: dict[str, dict] = {}

            for container in result.get("containers", []):
                name = container["name"]
                components_map[name] = {
                    "type": container["type"],
                    "deployment": name,
                    "containers": [name],
                    "repo_url": "",
                    "gitlab_service": "",
                    "confidence": 0.85,
                    "match_reason": f"bq_discovery:log_count={container['log_count']}",
                    "log_count_7d": container["log_count"],
                }

            if components_map:
                row["components"] = components_map
                enriched += 1
        except Exception as e:
            _log.debug(f"enrich_components_bq: {canonical}: {e}")

    if enriched:
        _save(registry)
        _log.info(f"enrich_components_bq: enriched {enriched} services in {namespace}")

    return enriched


def _infer_runtime_profile(metric_profile: dict) -> dict:
    """Infer language/framework/instrumentation from discovered metric names."""
    available = [m.lower() for m in metric_profile.get("available_metrics", [])]
    combined = " ".join(available)

    # Instrumentation detection
    if "http_server_request_duration_seconds" in combined:
        instrumentation = "otel"
    elif "grpc_server_handled_total" in combined:
        instrumentation = "grpc"
    elif "http_server_requests_seconds" in combined:
        instrumentation = "micrometer"
    elif "process_resident_memory_bytes" in combined or "process_cpu_seconds_total" in combined:
        instrumentation = "prometheus_client"
    else:
        instrumentation = "unknown"

    # Language hints from metric names
    if "dotnet" in combined or "aspnetcore" in combined:
        language = "dotnet"
    elif "jvm" in combined or "java" in combined:
        language = "java"
    elif "go_" in combined or "golang" in combined:
        language = "go"
    elif "nodejs" in combined or "node_" in combined:
        language = "nodejs"
    else:
        language = "unknown"

    return {
        "language": language,
        "framework": "unknown",
        "instrumentation": instrumentation,
    }


def build_registry_background(namespace: str) -> None:
    """Fire-and-forget background build."""
    t = threading.Thread(target=build_registry, args=(namespace,), daemon=True)
    t.start()


def assign_fast_metrics(namespace: str) -> int:
    """
    Instantly assign the 3 standard K8s infra metrics (cpu, memory, restarts)
    to all services using pod=~"service.*" pattern. No LLM, no GMP validation.

    These queries are guaranteed to work for any service that has pods running.
    App-specific metrics (latency, consumer, business) are discovered separately
    by enrich_observability() in the background.

    Returns count of services updated.
    """
    registry = _load()
    services = registry.get(namespace, {}).get("services", {})
    if not services:
        return 0

    updated = 0
    for canonical, row in services.items():
        profile = row.get("observability", {}).get("metric_profile", {})

        # Skip if already has validated metrics (don't overwrite LLM-discovered profiles)
        if profile.get("source") == "gmp_validated":
            continue

        # Generate standard infra queries using pod regex pattern
        fast_profile = {
            "cpu_query": f'sum(rate(container_cpu_cfs_periods_total{{kubernetes_namespace="{namespace}", pod=~"{canonical}.*"}}[5m]))',
            "memory_query": f'sum(container_memory_max_usage_bytes{{kubernetes_namespace="{namespace}", pod=~"{canonical}.*"}}) / 1048576',
            "restarts_query": f'sum(increase(kube_pod_container_status_restarts_total{{kubernetes_namespace="{namespace}", pod=~"{canonical}.*"}}[5m]))',
            "source": "fast_infra",
        }

        if "observability" not in row:
            row["observability"] = {}
        row["observability"]["metric_profile"] = fast_profile
        updated += 1

    if updated:
        _save(registry)
        _log.info(f"assign_fast_metrics: assigned infra metrics to {updated} services in {namespace}")

    return updated


def enrich_observability(namespace: str, max_services: int = 10,
                         service_filter: list[str] | None = None,
                         start_time: str = "", end_time: str = "") -> int:
    """
    Discover and store metric profiles for services in a namespace.
    service_filter: if provided, only enrich these specific services.
    start_time/end_time: investigation window — validates metrics against the
    incident period so historical metrics are not dropped from the profile.
    Skips services already enriched with fresh complete profiles.
    Returns count of services enriched.
    """
    from src.pipeline.metric_discovery import discover_metric_profile
    from src.graph.intelligence.container_classifier import classify_containers
    from src.integrations.kubernetes.kubernetes import _get_core, _labels, _ns

    registry = _load()
    services = registry.get(namespace, {}).get("services", {})
    if not services:
        return 0

    # If a filter is provided, only process those services
    candidates = (
        {k: v for k, v in services.items() if k in service_filter}
        if service_filter
        else dict(list(services.items())[:max_services])
    )

    enriched = 0
    for canonical, row in candidates.items():
        # Skip if already fully enriched recently
        # A profile is considered complete only if it has more than just the 3 K8s infra metrics
        obs = row.get("observability", {})
        profile = obs.get("metric_profile", {})
        discovered_at = profile.get("discovered_at", "")
        if discovered_at:
            try:
                from datetime import datetime, timezone
                dt = datetime.fromisoformat(discovered_at.replace("Z", "+00:00"))
                age_hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
                has_core = profile.get("cpu_metric") and profile.get("memory_metric")
                # Only skip if fresh AND has app-level metrics beyond the 3 K8s infra defaults
                # available_metrics > 3 means LLM classified real app metrics
                has_app_metrics = len(profile.get("available_metrics", [])) > 3
                if age_hours < 24 and has_core and has_app_metrics:
                    _log.debug(f"[REGISTRY METRIC DISCOVERY] {canonical} profile fresh and complete — skipping")
                    continue
                if age_hours < 24 and has_core and not has_app_metrics:
                    _log.info(
                        f"[REGISTRY METRIC DISCOVERY] {canonical} has only K8s infra metrics "
                        f"(available={profile.get('available_metrics', [])}) — re-enriching with full discovery"
                    )
            except Exception:
                pass

        # 1. Metric profile discovery — full mode so all discovered metrics are classified
        # enrich_observability always runs in a background thread so background=False is safe
        try:
            _log.info(f"[REGISTRY METRIC DISCOVERY] starting full enrichment for {canonical}/{namespace}")
            metric_profile = discover_metric_profile(canonical, namespace, background=False,
                                                     start_time=start_time, end_time=end_time)
            discovered_categories = [
                k.replace("_query", "")
                for k in metric_profile
                if k.endswith("_query") and metric_profile[k]
            ]
            _log.info(
                f"[REGISTRY METRIC DISCOVERY] {canonical} enriched: "
                f"source={metric_profile.get('source', 'unknown')} "
                f"categories={discovered_categories}"
            )
        except Exception as e:
            _log.warning(f"[REGISTRY METRIC DISCOVERY] {canonical}: {e}")
            metric_profile = {}

        # 2. Runtime profile (language/framework/instrumentation) from metric names
        runtime_profile = _infer_runtime_profile(metric_profile)

        # 3. Container classification from pod spec
        containers = []
        try:
            core = _get_core()
            for label in _labels(canonical):
                result = core.list_namespaced_pod(namespace=_ns(namespace), label_selector=label)
                if result.items:
                    pod = result.items[0]
                    from src.graph.nodes.k8s_container_resolution_node import _extract_container_spec
                    specs = [_extract_container_spec(c) for c in (pod.spec.containers or [])]
                    classified = classify_containers(specs)
                    containers = [{
                        "name": c["container_name"],
                        "role": c["container_role"],
                        "confidence": c["confidence"],
                    } for c in classified]
                    break
        except Exception as e:
            _log.debug(f"[REGISTRY CONTAINER DISCOVERY] {canonical}: {e}")

        # 4. Store in registry
        row["observability"] = {
            "metric_profile": metric_profile,
            "trace_profile": {"enabled": False, "backend": None},
        }
        row["runtime_profile"] = runtime_profile
        if containers:
            row["k8s_containers"] = containers

        enriched += 1

    if enriched:
        _save(registry)
        _log.info(f"[REGISTRY METRIC PROFILE SAVED] enriched {enriched} services in {namespace}")

    return enriched


# ── Resolve ───────────────────────────────────────────────────────────────────

def _all_rows(namespace: str) -> dict[str, dict]:
    registry = _load()
    return registry.get(namespace, {}).get("services", {})


def _scan_columns(name: str, rows: dict[str, dict]) -> dict | None:
    """Scan all columns of all rows for an exact match."""
    name_lower = name.lower()
    for canonical, row in rows.items():
        # Check k8s_and_prometheus
        if (row.get("k8s_and_prometheus") or "").lower() == name_lower:
            return row
        # Check gcp list
        if any(g.lower() == name_lower for g in row.get("gcp", [])):
            return row
        # Check gitlab columns
        if (row.get("gitlab_service") or "").lower() == name_lower:
            return row
        if (row.get("gitlab_cicd") or "").lower() == name_lower:
            return row
        # Check canonical
        if canonical.lower() == name_lower:
            return row
    return None


def _llm_resolve(name: str, rows: dict[str, dict], namespace: str) -> dict | None:
    """Ask LLM which row best matches the given name. Returns None if not confident."""
    try:
        from src.core.llm import invoke_bedrock_raw
        import re

        table = [
            {
                "canonical":      canonical,
                "k8s":            row.get("k8s_and_prometheus"),
                "gcp":            row.get("gcp", []),
                "gitlab_service": row.get("gitlab_service"),
                "gitlab_cicd":    row.get("gitlab_cicd"),
            }
            for canonical, row in rows.items()
        ]

        prompt = f"""Given this service registry table:
{json.dumps(table, indent=2)}

Which row best matches the service name: "{name}"?

Rules:
- Only match if genuinely confident — do NOT force a match
- Clear signals: shared words, prefix/suffix (e.g. "scheduler-production" → "scheduler")
- If the name looks unrelated to all rows — return null
- Confidence "low" means you are guessing — return null in that case

Return ONLY JSON:
{{"canonical": "<matched canonical or null>", "confidence": "high|medium|low"}}"""

        raw = invoke_bedrock_raw(prompt, max_tokens=200)
        m = re.search(r'\{.*\}', raw, re.DOTALL)
        if not m:
            return None
        result = json.loads(m.group())
        canonical = result.get("canonical")
        confidence = result.get("confidence", "low")

        if not canonical or confidence == "low" or canonical not in rows:
            _log.info(f"LLM could not confidently resolve '{name}' (confidence={confidence}) — needs user confirmation")
            _save_unresolved(name, namespace)
            return None

        _log.info(f"LLM resolved '{name}' → '{canonical}' (confidence={confidence})")
        return rows[canonical]
    except Exception as e:
        _log.warning(f"LLM resolve failed for '{name}': {e}")
    return None


def _save_unresolved(name: str, namespace: str | None) -> None:
    """Save an unresolved name so the UI can prompt the user to map it manually."""
    if not name:
        return
    reg = _load()
    ns_key = namespace or "_unknown"
    reg.setdefault("_unresolved", {}).setdefault(ns_key, [])
    if name not in reg["_unresolved"][ns_key]:
        reg["_unresolved"][ns_key].append(name)
        _save(reg)


def get_unresolved(namespace: str) -> list[str]:
    """Return list of service names that could not be confidently mapped."""
    reg = _load()
    return reg.get("_unresolved", {}).get(namespace, [])


def resolve_unresolved(gcp_name: str, canonical: str, namespace: str) -> None:
    """User manually confirms a mapping. Saves to gcp column and clears from unresolved."""
    registry = _load()
    services = registry.get(namespace, {}).get("services", {})
    if canonical in services:
        gcp_list = services[canonical].get("gcp", [])
        if gcp_name not in gcp_list:
            gcp_list.append(gcp_name)
            services[canonical]["gcp"] = gcp_list
    # Remove from unresolved
    unresolved = registry.get("_unresolved", {}).get(namespace, [])
    if gcp_name in unresolved:
        unresolved.remove(gcp_name)
    _save(registry)
    _log.info(f"User confirmed: '{gcp_name}' → '{canonical}' in {namespace}")


def _save_gcp_name(name: str, row: dict, namespace: str) -> None:
    """Add a GCP name to the matched row's gcp list."""
    registry = _load()
    canonical = row["canonical"]
    services = registry.get(namespace, {}).get("services", {})
    if canonical in services:
        gcp_list = services[canonical].get("gcp", [])
        if name not in gcp_list:
            gcp_list.append(name)
            services[canonical]["gcp"] = gcp_list
            _save(registry)


def resolve(name: str, namespace: str) -> dict | None:
    """
    Resolve any service name to its full registry row.
    Checks all columns first, then fuzzy/substring, falls back to LLM, saves result for next time.
    Returns None if no match found.
    """
    if not name or name == "unknown":
        return None

    rows = _all_rows(namespace)
    if not rows:
        return None

    # 1. Exact column scan
    row = _scan_columns(name, rows)
    if row:
        return row

    # 2. Fuzzy substring match — normalize spaces/hyphens and find best partial match
    row = _fuzzy_match(name, rows)
    if row:
        return row

    # 3. LLM fallback
    row = _llm_resolve(name, rows, namespace)
    if row:
        _save_gcp_name(name, row, namespace)
        return row

    return None


def _fuzzy_match(name: str, rows: dict[str, dict]) -> dict | None:
    """
    Fuzzy substring match: normalizes user input and finds best partial match.
    
    Pure generic logic — no hardcoded suffixes or service-specific rules.
    Works by normalizing separators and finding substring/prefix matches.
    
    Examples:
      "n1 objective" → normalized "analytics-service" → matches "analytics-api" (prefix)
      "plan outcome" → normalized "order-service" → matches "order-service" (prefix)
      "pdp api" → normalized "catalog-api" → exact match on canonical
    """
    # Normalize: lowercase, replace spaces/underscores with hyphens
    normalized = name.lower().strip().replace(" ", "-").replace("_", "-")
    
    if not normalized or len(normalized) < 3:
        return None
    
    # Find all canonical names where normalized input is a prefix or substring
    matches = []
    for canonical, row in rows.items():
        canonical_lower = canonical.lower()
        
        if canonical_lower == normalized:
            # Exact match after normalization
            return row
        
        if canonical_lower.startswith(normalized):
            # Input is a prefix of canonical: "order-service" matches "order-service"
            diff = len(canonical_lower) - len(normalized)
            matches.append((canonical, row, diff))
        elif normalized in canonical_lower:
            # Input is a substring of canonical
            diff = len(canonical_lower) - len(normalized)
            matches.append((canonical, row, diff))
    
    if matches:
        # Sort by smallest difference (closest match = most specific)
        matches.sort(key=lambda x: x[2])
        best_canonical, best_row, diff = matches[0]
        
        # Check for ambiguity: if multiple matches have similar diff, it's ambiguous
        if len(matches) > 1 and matches[1][2] - diff < 5:
            # Two or more matches are equally close — ambiguous, let LLM or user decide
            _log.info(
                f"[resolve] fuzzy match ambiguous: '{name}' → "
                f"[{matches[0][0]} (diff={matches[0][2]}), {matches[1][0]} (diff={matches[1][2]})]"
            )
            return None
        
        # Only accept if the leftover is reasonable (e.g. "-api", "-reporting" = short suffix)
        if diff < 15:
            _log.info(f"[resolve] fuzzy match: '{name}' → '{best_canonical}' (diff={diff})")
            return best_row
    
    return None


# ── Convenience accessors ─────────────────────────────────────────────────────

def get_k8s_name(gcp_name: str, namespace: str) -> str:
    """Resolve GCP service name → k8s_and_prometheus name."""
    row = resolve(gcp_name, namespace)
    return row["k8s_and_prometheus"] if row else gcp_name


def get_gitlab_service(k8s_name: str, namespace: str) -> str | None:
    """Resolve k8s name → GitLab source code repo name."""
    row = resolve(k8s_name, namespace)
    return row.get("gitlab_service") if row else None


def get_gitlab_cicd(k8s_name: str, namespace: str) -> str | None:
    """Resolve k8s name → GitLab CI/CD repo name."""
    row = resolve(k8s_name, namespace)
    return row.get("gitlab_cicd") if row else None


def confirm_service(canonical: str, namespace: str) -> None:
    """Mark a service as confirmed — called after K8s successfully found pods."""
    registry = _load()
    services = registry.get(namespace, {}).get("services", {})
    if canonical in services:
        services[canonical]["confirmed"] = True
        _save(registry)


def update_row(canonical: str, namespace: str, **fields) -> None:
    """Update specific fields of a registry row. Used for user corrections.
    Resets confirmed=False since the mapping changed."""
    registry = _load()
    services = registry.get(namespace, {}).get("services", {})
    if canonical not in services:
        return
    for field, value in fields.items():
        services[canonical][field] = value
    # Reset confirmed — user changed something, needs re-verification
    services[canonical]["confirmed"] = False
    services[canonical]["resolved_by"] = "manual"
    _save(registry)
    _log.info(f"User updated {canonical}.{list(fields.keys())} in {namespace}")


def enrich_gcp_names(gcp_names: list[str], namespace: str) -> int:
    """
    Given a list of GCP service names from bootstrap traces,
    ask LLM to match each to a registry row in one shot.
    Saves matches to the gcp column. Returns count of names mapped.
    """
    rows = _all_rows(namespace)
    if not rows:
        _log.warning(f"enrich_gcp_names: no registry rows for {namespace} — skipping")
        return 0

    # Filter out names already mapped
    unmapped = []
    for name in gcp_names:
        if not _scan_columns(name, rows):
            unmapped.append(name)

    if not unmapped:
        _log.info("enrich_gcp_names: all names already mapped")
        return 0

    try:
        from src.core.llm import invoke_bedrock_raw
        import re

        table = [
            {"canonical": c, "k8s": r.get("k8s_and_prometheus"), "gitlab_service": r.get("gitlab_service")}
            for c, r in rows.items()
        ]

        prompt = f"""You are mapping GCP OTel service names to a service registry table.

Registry table (canonical = k8s deployment name):
{json.dumps(table, indent=2)}

GCP service names to map (from distributed traces):
{json.dumps(unmapped, indent=2)}

For each GCP name, find the best matching canonical row.
Rules:
- Only match if you are genuinely confident — do NOT force a match
- A name like "scheduler-production" clearly matches "scheduler" — return it
- A name like "some-unknown-svc" that has no close match — return null
- Matching signals: shared words, prefix/suffix relationship, same abbreviation

Return ONLY a JSON array:
[
  {{"gcp_name": "scheduler-production", "canonical": "scheduler", "confidence": "high"}},
  {{"gcp_name": "some-unknown-svc", "canonical": null, "confidence": "low"}},
  ...
]"""

        raw = invoke_bedrock_raw(prompt, max_tokens=2000)
        m = re.search(r'\[.*\]', raw, re.DOTALL)
        if not m:
            return 0

        mappings = json.loads(m.group())
        registry = _load()
        services = registry.get(namespace, {}).get("services", {})
        mapped = 0
        unresolved = []

        for item in mappings:
            gcp_name = item.get("gcp_name")
            canonical = item.get("canonical")
            confidence = item.get("confidence", "low")
            if not gcp_name:
                continue
            if not canonical or canonical not in services or confidence == "low":
                unresolved.append(gcp_name)
                continue
            gcp_list = services[canonical].get("gcp", [])
            if gcp_name not in gcp_list:
                gcp_list.append(gcp_name)
                services[canonical]["gcp"] = gcp_list
                mapped += 1

        if mapped:
            _save(registry)
            _log.info(f"enrich_gcp_names: mapped {mapped} GCP names for {namespace}")
        if unresolved:
            _log.info(f"enrich_gcp_names: {len(unresolved)} unresolved names need user confirmation: {unresolved}")
            # Save unresolved so UI can prompt user
            reg = _load()
            reg.setdefault("_unresolved", {}).setdefault(namespace, [])
            for name in unresolved:
                if name not in reg["_unresolved"][namespace]:
                    reg["_unresolved"][namespace].append(name)
            _save(reg)
        return mapped

    except Exception as e:
        _log.warning(f"enrich_gcp_names LLM call failed: {e}")
        return 0
