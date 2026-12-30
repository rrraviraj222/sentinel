"""
Metric Discovery
==================
Builds a metric profile for a service using real GMP data.

Flow:
1. Read artifacts/metric_discovery/service_metrics_map.json
   (produced by scripts/discover_all_metrics.py).
   If the service is not in the map (new service), run live GMP discovery
   on-demand and cache the result back into the map.
2. Use LLM to classify each discovered metric into a semantic category
   (cpu, memory, latency, errors, restarts, consumer_active, ...)
3. For each classified metric, find the right label selector by testing
   against live GMP data
4. Store only validated working queries in the registry

No hardcoded metric name lists. The LLM reads what actually exists.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from src.common.logger import get_logger
from src.core.config import GCP_PROJECTS
from src.pipeline.metric_vocab import (
    METRIC_CATEGORY_DESCRIPTIONS, CATEGORY_FIELD_DESCRIPTION, SKIP_RULE
)

logger = get_logger()

_GCP_PROJECT_ID = GCP_PROJECTS[0] if GCP_PROJECTS else ""
_DISCOVERY_MAP  = Path("artifacts/metric_discovery/service_metrics_map.json")

# ── Label strategies (in priority order) ─────────────────────────────────────

_LABEL_STRATEGIES = [
    {"label": "app_kubernetes_io_name", "pattern": "{service}",    "regex": False, "confidence": "high"},
    {"label": "app",                    "pattern": "{service}",    "regex": False, "confidence": "high"},
    {"label": "pod",                    "pattern": "{service}.*",  "regex": True,  "confidence": "high"},
    {"label": "kubernetes_pod_name",    "pattern": "{service}.*",  "regex": True,  "confidence": "high"},
    {"label": "container",              "pattern": "{service}.*",  "regex": True,  "confidence": "medium"},
    {"label": "job",                    "pattern": "{service}.*",  "regex": True,  "confidence": "medium"},
    {"label": "http_route",             "pattern": "/{compact}.*", "regex": True,  "confidence": "medium"},
    {"label": "grpc_service",           "pattern": "{compact}.*",  "regex": True,  "confidence": "low"},
]

# ── Core categories always needed (used in background enrichment) ─────────────
_CORE_CATEGORIES = {"cpu", "memory", "restarts"}


# ── Public API ────────────────────────────────────────────────────────────────

def discover_metric_profile(
    service: str,
    namespace: str,
    project: str = "",
    background: bool = False,
    start_time: str = "",
    end_time: str = "",
) -> dict:
    """
    Build a metric profile for a service.

    1. Load metrics that discover_all_metrics.py found for this service.
    2. Use LLM to classify them into semantic categories.
    3. Validate each category's query against live GMP.
    4. Return profile dict for storage in registry.

    background=True: only core metrics (cpu/memory/restarts), sequential.
    background=False: all categories, parallel.
    start_time/end_time: if provided, validate queries against this historical
    window instead of the current window. Pass the investigation window so
    metrics that only had data during the incident are not dropped.
    """
    project = project or _GCP_PROJECT_ID
    if not project:
        return _empty_profile("no_gcp_project")

    logger.info(f"[REGISTRY METRIC DISCOVERY] service={service} namespace={namespace}")

    # Step 1: load discovered metrics from map (live probe if service is new)
    service_metrics = _load_service_metrics(service, namespace, project)

    if not service_metrics:
        # Live probe also returned nothing — service has no metrics in GMP yet
        # Fall back to universal K8s infra metrics as a last resort
        service_metrics = [
            "container_cpu_usage_seconds_total",
            "container_memory_working_set_bytes",
            "kube_pod_container_status_restarts_total",
        ]
        logger.info(f"[REGISTRY METRIC DISCOVERY] no metrics found for {service} — using K8s infra defaults")

    # Background mode: skip LLM classification, just probe core infra metrics
    if background:
        return _discover_core_only(service, namespace, project, service_metrics, start_time=start_time, end_time=end_time)

    # Step 2: LLM classifies discovered metrics into categories
    classified = _llm_classify_metrics(service, service_metrics)
    logger.info(f"[REGISTRY METRIC DISCOVERY] LLM classified {len(classified)} categories for {service}")

    # Step 3: validate each category's metrics against live GMP
    compact = _compact(service)
    compact_prefixes = _compact_prefixes(service)
    discovered = {}

    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=min(len(classified), 8)) as executor:
        futures = {
            executor.submit(
                _validate_category,
                category=category,
                metrics=metrics,
                service=service,
                compact=compact,
                compact_prefixes=compact_prefixes,
                namespace=namespace,
                project=project,
                start_time=start_time,
                end_time=end_time,
            ): category
            for category, metrics in classified.items()
        }
        for future in as_completed(futures):
            category = futures[future]
            try:
                profile = future.result()
                if profile:
                    discovered[category] = profile
                    logger.info(
                        f"[REGISTRY METRIC PROFILE SAVED] {category}: "
                        f"metric={profile['metric']} label={profile['label']}"
                    )
            except Exception as e:
                logger.debug(f"[REGISTRY METRIC DISCOVERY] {category} failed: {e}")

    if not discovered:
        logger.info(f"[REGISTRY METRIC DISCOVERY] no metrics validated for {service}/{namespace}")
        return _empty_profile("no_metrics_found")

    return _build_profile(discovered)


def build_promql_from_profile(
    profile: dict,
    service: str,
    namespace: str,
    metric_type: str,
) -> str | None:
    """Return the validated query from the profile if available."""
    if not profile:
        return None
    query_key = f"{metric_type}_query"
    if profile.get(query_key):
        return profile[query_key]
    metric_name = profile.get(f"{metric_type}_metric")
    if not metric_name:
        return None
    return _build_query(metric_type, metric_name,
                        f'kubernetes_namespace="{namespace}", app_kubernetes_io_name="{service}"')


# ── Internal ──────────────────────────────────────────────────────────────────

def _load_service_metrics(service: str, namespace: str = "", project: str = "") -> list[str]:
    """
    Load metrics for a service from the discovery map.
    If the service is absent (new service), run live GMP discovery on-demand
    and cache the result back into the map for future calls.
    """
    try:
        data: dict = {}
        if _DISCOVERY_MAP.exists():
            data = json.loads(_DISCOVERY_MAP.read_text(encoding="utf-8"))
        metrics = data.get("services", {}).get(service, [])
        if metrics:
            logger.info(f"[REGISTRY METRIC DISCOVERY] loaded {len(metrics)} metrics from map for {service}")
            return metrics
    except Exception as e:
        logger.debug(f"[REGISTRY METRIC DISCOVERY] failed to load map: {e}")
        data = {}

    # Service not in map — discover live
    logger.info(f"[REGISTRY METRIC DISCOVERY] {service} not in map — running live GMP discovery (namespace={namespace})")
    metrics = _live_discover(service, namespace or "production", project or _GCP_PROJECT_ID)
    if metrics:
        _cache_to_map(data, service, metrics)
        logger.info(f"[REGISTRY METRIC DISCOVERY] live probe cached {len(metrics)} metrics for {service}")
    else:
        logger.warning(f"[REGISTRY METRIC DISCOVERY] live probe returned 0 metrics for {service} — will use K8s infra defaults")
    return metrics


def _live_discover(service: str, namespace: str, project: str) -> list[str]:
    """Probe GMP for metrics that have data for this service.
    Reuses _filter/_discover from discover_all_metrics to avoid duplication.
    """
    import requests
    from scripts.discover_all_metrics import _filter, _discover, _base, _gmp_get

    try:
        base = _base(project)
        all_metrics_data = _gmp_get(f"{base}/label/__name__/values", timeout=30)
        all_metrics = all_metrics_data.get("data", [])
        candidates = _filter(all_metrics)
        logger.info(f"[REGISTRY METRIC DISCOVERY] live probe: {len(candidates)} candidates for {service}")

        metrics = _discover(base, service, namespace, candidates)
        logger.info(f"[REGISTRY METRIC DISCOVERY] live probe found {len(metrics)} metrics for {service}")
        return metrics
    except Exception as e:
        logger.warning(f"[REGISTRY METRIC DISCOVERY] live probe failed for {service}: {e}")
        return []


def _cache_to_map(existing_data: dict, service: str, metrics: list[str]) -> None:
    """Write newly discovered metrics back into the map file."""
    try:
        _DISCOVERY_MAP.parent.mkdir(parents=True, exist_ok=True)
        existing_data.setdefault("services", {})[service] = metrics
        _DISCOVERY_MAP.write_text(json.dumps(existing_data, indent=2), encoding="utf-8")
        logger.info(f"[REGISTRY METRIC DISCOVERY] cached {len(metrics)} metrics for {service} into map")
    except Exception as e:
        logger.debug(f"[REGISTRY METRIC DISCOVERY] failed to cache map: {e}")


def _llm_classify_metrics(service: str, metrics: list[str]) -> dict[str, list[str]]:
    """
    Use LLM to classify discovered metric names into semantic categories.
    Returns {category: [metric_name, ...]} dict.
    No hardcoded metric names — the LLM reads what's actually there.
    """
    from langchain_core.prompts import ChatPromptTemplate
    from pydantic import BaseModel, Field
    from src.core.llm import get_chat_llm

    class MetricCategory(BaseModel):
        category: str = Field(description=CATEGORY_FIELD_DESCRIPTION)
        metric: str

    class MetricClassification(BaseModel):
        classifications: list[MetricCategory]

    prompt = ChatPromptTemplate.from_messages([
        ("system", f"""You are classifying Prometheus metric names for a Kubernetes service into observability categories.
Return exactly one classification per metric — do not skip any.

{METRIC_CATEGORY_DESCRIPTIONS}

{SKIP_RULE}

Service being classified: {{service}}"""),
        ("human", "Classify each of these {count} metrics (one entry per metric):\n{metrics}"),
    ])

    llm = get_chat_llm().with_structured_output(MetricClassification)
    result: MetricClassification = (prompt | llm).invoke({
        "service": service,
        "count": len(metrics),
        "metrics": "\n".join(metrics),
    })

    classified: dict[str, list[str]] = {}
    for item in result.classifications:
        if item.category == "skip":
            continue
        classified.setdefault(item.category, []).append(item.metric)

    return classified


def _discover_core_only(
    service: str, namespace: str, project: str, service_metrics: list[str],
    start_time: str = "", end_time: str = "",
) -> dict:
    """Background mode: validate only core K8s metrics sequentially."""
    # Core metrics are always infra-level — use known metric names
    core_candidates = {
        "cpu":      [m for m in service_metrics if "cpu" in m and "container" in m]
                    or ["container_cpu_usage_seconds_total"],
        "memory":   [m for m in service_metrics if "memory" in m and "container" in m]
                    or ["container_memory_working_set_bytes"],
        "restarts": [m for m in service_metrics if "restart" in m]
                    or ["kube_pod_container_status_restarts_total"],
    }

    compact = _compact(service)
    compact_prefixes = _compact_prefixes(service)
    discovered = {}

    for category, metrics in core_candidates.items():
        try:
            profile = _validate_category(
                category=category, metrics=metrics, service=service,
                compact=compact, compact_prefixes=compact_prefixes,
                namespace=namespace, project=project, sequential=True,
                start_time=start_time, end_time=end_time,
            )
            if profile:
                discovered[category] = profile
                logger.info(
                    f"[REGISTRY METRIC PROFILE SAVED] {category}: "
                    f"metric={profile['metric']} label={profile['label']}"
                )
        except Exception as e:
            logger.debug(f"[REGISTRY METRIC DISCOVERY] {category} failed: {e}")

    if not discovered:
        return _empty_profile("no_metrics_found")
    return _build_profile(discovered)


def _validate_category(
    category: str,
    metrics: list[str],
    service: str,
    compact: str,
    compact_prefixes: list[str] | None = None,
    namespace: str = "",
    project: str = "",
    sequential: bool = False,
    start_time: str = "",
    end_time: str = "",
) -> dict | None:
    """Test candidate metrics + label strategies against live GMP. Return first hit."""
    prefixes = compact_prefixes or [compact]
    candidates = []

    for strategy in _LABEL_STRATEGIES:
        label = strategy["label"]
        for metric in metrics:
            if label in ("http_route", "grpc_service"):
                for prefix in prefixes:
                    pattern = strategy["pattern"].format(service=service, compact=prefix)
                    matcher = f'{label}=~"{pattern}"' if strategy["regex"] else f'{label}="{pattern}"'
                    query = _build_query(category, metric, f'kubernetes_namespace="{namespace}", {matcher}')
                    if query:
                        candidates.append((metric, strategy, query))
            else:
                pattern = strategy["pattern"].format(service=service, compact=compact)
                matcher = f'{label}=~"{pattern}"' if strategy["regex"] else f'{label}="{pattern}"'
                query = _build_query(category, metric, f'kubernetes_namespace="{namespace}", {matcher}')
                if query:
                    candidates.append((metric, strategy, query))

    if not candidates:
        return None

    if sequential:
        for metric, strategy, query in candidates:
            try:
                if _has_data(query, project, background=True, start_time=start_time, end_time=end_time):
                    return _make_profile(metric, strategy, query, service, compact, category)
            except Exception:
                continue
        return None

    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=min(len(candidates), 8)) as executor:
        future_map = {
            executor.submit(_has_data, query, project, False, start_time, end_time): (metric, strategy, query)
            for metric, strategy, query in candidates
        }
        for future in as_completed(future_map):
            metric, strategy, query = future_map[future]
            try:
                if future.result():
                    return _make_profile(metric, strategy, query, service, compact, category)
            except Exception:
                continue
    return None


def _make_profile(metric, strategy, query, service, compact, category) -> dict:
    label = strategy["label"]
    pattern = strategy["pattern"].format(service=service, compact=compact)
    logger.info(
        f"[REGISTRY METRIC DISCOVERY] validated {category} "
        f"via {label}={pattern} metric={metric}"
    )
    return {
        "metric":        metric,
        "query":         query,
        "label":         label,
        "match_pattern": pattern,
        "confidence":    strategy["confidence"],
        "validated":     True,
        "profile_type":  category,
    }


def _build_profile(discovered: dict) -> dict:
    """Flatten discovered categories into the registry profile format."""
    all_metrics = list({p["metric"] for p in discovered.values()})
    profile = {
        "available_metrics": all_metrics,
        "label_profiles":    discovered,
        "source":            "gmp_validated",
        "discovered_at":     _now_iso(),
    }
    # Write a _query and _metric field for every category the LLM discovered
    # — no hardcoded list, so custom_business and any novel category are included
    for category, p in discovered.items():
        profile[f"{category}_metric"] = p.get("metric")
        profile[f"{category}_query"]  = p.get("query")

    # request_query = error_query without status filter (convenience alias)
    error_q = profile.get("error_query") or ""
    profile["request_metric"] = profile.get("error_metric")
    profile["request_query"]  = error_q.replace(', http_response_status_code="500"', "")

    return profile


# Cache: (category, metric) -> PromQL template string with {label_filter} placeholder, or None
_query_template_cache: dict[tuple[str, str], str | None] = {}


def _build_query(category: str, metric: str, label_filter: str) -> str | None:
    """
    Build a PromQL query for a category + metric.
    LLM generates the template once per (category, metric) pair and caches it.
    The label_filter is substituted after — so the LLM is called once regardless
    of how many label strategies are tested for the same metric.
    Falls back to rule-based logic if LLM is unavailable.
    """
    cache_key = (category, metric)
    if cache_key in _query_template_cache:
        template = _query_template_cache[cache_key]
        return template.replace("{label_filter}", label_filter) if template else None

    template = _llm_query_template(category, metric)
    _query_template_cache[cache_key] = template
    return template.replace("{label_filter}", label_filter) if template else None


def _llm_query_template(category: str, metric: str) -> str | None:
    """Ask LLM for the correct PromQL template for this (category, metric) pair."""
    try:
        from langchain_core.prompts import ChatPromptTemplate
        from pydantic import BaseModel, Field
        from src.core.llm import get_chat_llm

        class QueryTemplate(BaseModel):
            template: str = Field(
                description=(
                    "PromQL expression using literal {label_filter} as placeholder for label selectors. "
                    "Return the string 'none' if this metric cannot produce useful data for this category."
                )
            )
            reason: str = Field(description="One sentence explaining the choice")

        prompt = ChatPromptTemplate.from_messages([
            ("system", """You are a PromQL expert building queries for Kubernetes service observability.
Given a Prometheus metric name and its observability category, return the correct PromQL template.

Use the literal string {label_filter} as a placeholder — it will be substituted with real label selectors.

Rules:
- Histograms (*_bucket suffix): histogram_quantile(0.95, sum by (le) (rate(METRIC{{label_filter}}[5m])))
- CPU seconds (*_seconds_total with cpu category): sum(rate(METRIC{{label_filter}}[5m])) * 1000
- Memory bytes: sum(METRIC{{label_filter}}) / 1048576
- Restart counters: sum(increase(METRIC{{label_filter}}[5m]))
- Counters (*_total, *_count) for error category: sum(rate(METRIC{{label_filter}}[5m]))
- Active gauges (consumer_active, connection counts): sum(METRIC{{label_filter}})
- Generic counters: sum(rate(METRIC{{label_filter}}[5m]))
- Generic gauges: sum(METRIC{{label_filter}})
- Return 'none' only if the metric truly cannot represent this category"""),
            ("human", "Category: {category}\nMetric: {metric}"),
        ])

        llm = get_chat_llm().with_structured_output(QueryTemplate)
        result: QueryTemplate = (prompt | llm).invoke({
            "category": category,
            "metric": metric,
        })

        raw = result.template.strip()
        if raw.lower() in ("none", "", "null"):
            logger.debug(f"[BUILD_QUERY] {category}/{metric} → none ({result.reason})")
            return None
        logger.debug(f"[BUILD_QUERY] {category}/{metric} → {raw[:60]} ({result.reason})")
        return raw

    except Exception as e:
        logger.debug(f"[BUILD_QUERY] LLM failed for {category}/{metric}: {e} — using rule fallback")
        return _rule_based_template(category, metric)


def _rule_based_template(category: str, metric: str) -> str | None:
    """Minimal rule-based fallback used only when LLM is unavailable."""
    if "bucket" in metric:
        return "histogram_quantile(0.95, sum by (le) (rate({metric}{{{{label_filter}}}}[5m])))".replace("{metric}", metric)
    if "restart" in metric:
        return f"sum(increase({metric}{{{{label_filter}}}}[5m]))"
    if "seconds" in metric and category == "cpu":
        return f"sum(rate({metric}{{{{label_filter}}}}[5m])) * 1000"
    if "bytes" in metric and category == "memory":
        return f"sum({metric}{{{{label_filter}}}}) / 1048576"
    if "total" in metric or "count" in metric:
        return f"sum(rate({metric}{{{{label_filter}}}}[5m]))"
    return f"sum({metric}{{{{label_filter}}}})"


def _has_data(query: str, project: str, background: bool = True,
              start_time: str = "", end_time: str = "") -> bool:
    """Test a PromQL query against GMP.
    Uses the provided investigation window if given, otherwise falls back
    to a 6-hour current window so infrequent metrics are not dropped.
    """
    try:
        from src.core.rate_limiter import query_gmp_safe
        from datetime import datetime, timedelta, timezone
        if start_time and end_time:
            # Use the investigation window — validates metrics against the actual incident period
            win_start, win_end = start_time, end_time
            logger.debug(f"[HAS_DATA] validating against investigation window {win_start} -> {win_end}")
        else:
            now = datetime.now(timezone.utc)
            win_start = (now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
            win_end   = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        result = query_gmp_safe(project, query, win_start, win_end, "5m", background=background)
        if result.get("status") in ("error", "degraded"):
            return False
        return any(series.get("values") for series in result.get("data", {}).get("result", []))
    except Exception:
        return False


def _compact(service: str) -> str:
    return re.sub(r"[-_]", "", service.lower())


def _compact_prefixes(service: str) -> list[str]:
    parts = re.split(r"[-_]", service.lower())
    return ["".join(parts[:i]) for i in range(len(parts), 1, -1)]


def _empty_profile(reason: str) -> dict:
    return {
        "available_metrics": [],
        "label_profiles":    {},
        "source":            "unknown",
        "discovery_failed":  reason,
    }


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
