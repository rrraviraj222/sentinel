"""
Service Component Resolver
===========================
Maps a logical service name (e.g. "order-service") to its actual
runtime components discovered from the namespace inventory.

Matching priority (deterministic first, LLM last):
  1. Exact match          — "order-service" == deployment name
  2. Prefix-boundary      — deployment starts with base + "-"
  3. Label match          — app.kubernetes.io/name, app, service, component
  4. Registry mapping     — service_registry canonical / k8s_and_prometheus
  5. GitLab repo mapping  — gitlab_service field in registry
  6. LLM classification   — only for ambiguous cases, confidence >= 0.8 required

LLM is explicitly told:
  "Group only if there is exact/prefix/label/repo evidence.
   Do NOT group by semantic similarity alone."

Output:
{
    "logical_service": "order-service",
    "namespace": "production",
    "components": [
        {
            "name": "order-service-api",
            "type": "api",
            "kind": "deployment",
            "namespace": "production",
            "containers": ["order-service-api"],
            "labels": {...},
            "repo_url": "...",
            "confidence": 0.95,
            "match_reason": "prefix_boundary"
        },
        ...
    ],
    "query_names": ["order-service-api", "order-service-compute"],
    "ambiguous": [],
    "source": "deterministic" | "llm_enriched" | "registry_only" | "fallback"
}
"""

from __future__ import annotations

import json
import re
from typing import Literal

from src.common.logger import get_logger

logger = get_logger()

ComponentType = Literal["api", "worker_compute", "gateway", "query", "scheduler", "batch", "unknown"]

# Minimal suffix → type map used ONLY by the component resolver during initial discovery.
# At runtime, components are looked up from the registry (populated by BQ or K8s discovery).
# This map is the last-resort fallback for type inference when discovering new components.
_SUFFIX_TYPE_MAP: dict[str, str] = {
    "-domain-server": "api",
    "-generator-server": "api",
    "-api": "api",
    "-server": "api",
    "-service": "api",
    "-compute": "worker_compute",
    "-worker": "worker_compute",
    "-consumer": "worker_compute",
    "-processor": "worker_compute",
    "-outbox": "worker_compute",
    "-job": "batch",
    "-batch": "batch",
    "-gateway": "gateway",
    "-query": "query",
    "-scheduler": "scheduler",
}


def get_component_suffixes() -> list[str]:
    """Return list of known component suffixes, longest first (for greedy matching)."""
    return sorted(_SUFFIX_TYPE_MAP.keys(), key=len, reverse=True)


def get_suffix_type_map() -> dict[str, str]:
    """Return suffix → component type map."""
    return dict(_SUFFIX_TYPE_MAP)

# Minimum LLM confidence to accept a grouping
_LLM_MIN_CONFIDENCE = 0.80
# Hard cap on candidates sent to LLM — prevents 50-deployment prompts
_MAX_LLM_CANDIDATES = 10


def resolve_service_components(
    service_name: str,
    namespace: str,
    inventory: dict | None = None,
    registry_services: dict | None = None,
) -> dict:
    """
    Resolve a logical service name to its real runtime components.

    Args:
        service_name:      User-provided or parsed service name
        namespace:         K8s namespace
        inventory:         Pre-fetched namespace inventory (fetched if None)
        registry_services: Pre-loaded registry services dict (loaded if None)

    Returns:
        Component resolution result dict (see module docstring).
    """
    if inventory is None:
        from src.graph.intelligence.runtime_inventory import get_namespace_inventory
        inventory = get_namespace_inventory(namespace)

    if registry_services is None:
        registry_services = _load_registry_services(namespace)

    # Use deploy_name (actual K8s deployment name) for matching, not name
    # (which is label-derived and can be identical for multiple deployments)
    deployment_names = [
        d.get("deploy_name") or d["name"]
        for d in inventory.get("deployments", [])
    ]
    # Deduplicate while preserving order
    deployment_names = list(dict.fromkeys(deployment_names))
    # Build labels map keyed by deploy_name
    labels_map = {}
    for d in inventory.get("deployments", []):
        key = d.get("deploy_name") or d["name"]
        labels_map[key] = d.get("labels", {})
    # Merge with inventory-level labels map as fallback
    for k, v in inventory.get("labels", {}).items():
        if k not in labels_map:
            labels_map[k] = v

    if not deployment_names:
        # No inventory — fall back to registry only
        return _resolve_from_registry_only(service_name, namespace, registry_services)

    # ── Step 1: Normalise the query name ─────────────────────────────────────
    base = _strip_known_suffix(service_name)

    # ── Step 2: Deterministic matching ───────────────────────────────────────
    matched: list[dict] = []
    ambiguous_names: list[str] = []

    for dep_name in deployment_names:
        reason = _deterministic_match(dep_name, service_name, base, labels_map, registry_services)
        if reason:
            component = _build_component(dep_name, namespace, inventory, registry_services, reason)
            matched.append(component)

    # ── Step 3: LLM for plausible-only unmatched deployments ─────────────────
    # Fix #1: never send all 50 unmatched deployments to LLM.
    # Only send candidates that share a token or prefix with the base name.
    # Fix #2: never send candidates that are already their own canonical service
    # in the registry — they own themselves and shouldn't be claimed by others.
    matched_names = {c["name"] for c in matched}
    unmatched = [n for n in deployment_names if n not in matched_names]
    unmatched = [n for n in unmatched if n not in registry_services or n == service_name]
    # Also exclude candidates that are clearly components of a DIFFERENT
    # canonical service (e.g. order-service-api belongs to
    # order-service, not reporting-api)
    unmatched = [
        n for n in unmatched
        if not _belongs_to_other_service(n, service_name, registry_services)
    ]
    plausible = [n for n in unmatched if _is_plausible_candidate(base, n)][:_MAX_LLM_CANDIDATES]

    if plausible:
        llm_results = _llm_classify(service_name, base, plausible, labels_map)
        for item in llm_results:
            dep_name = item.get("component", "")
            confidence = float(item.get("confidence", 0.0))
            relationship = item.get("relationship", "unrelated")
            if relationship == "same_service_component" and confidence >= _LLM_MIN_CONFIDENCE:
                component = _build_component(
                    dep_name, namespace, inventory, registry_services,
                    f"llm:{item.get('reason', '')[:60]}"
                )
                component["confidence"] = confidence
                matched.append(component)
            elif relationship == "ambiguous":
                ambiguous_names.append(dep_name)

    # ── Step 4: Ensure the base service itself is always included ─────────────
    matched_names = {c["name"] for c in matched}
    if service_name not in matched_names:
        # Check if it exists in inventory or registry
        if service_name in deployment_names:
            matched.insert(0, _build_component(
                service_name, namespace, inventory, registry_services, "exact"
            ))
        elif service_name in registry_services:
            matched.insert(0, _build_component(
                service_name, namespace, inventory, registry_services, "registry_exact"
            ))

    query_names = [c["name"] for c in matched]

    # Deduplicate components — same deployment can appear via multiple match paths
    seen_comps: set[str] = set()
    deduped: list[dict] = []
    for c in matched:
        if c["name"] not in seen_comps:
            seen_comps.add(c["name"])
            deduped.append(c)
    matched = deduped
    query_names = [c["name"] for c in matched]

    source = "fallback"
    if matched:
        has_llm = any("llm:" in c.get("match_reason", "") for c in matched)
        source = "llm_enriched" if has_llm else "deterministic"
    elif registry_services:
        source = "registry_only"

    logger.info(
        f"[component_resolver] service={service_name} namespace={namespace} "
        f"components={query_names} ambiguous={ambiguous_names} source={source}"
    )

    return {
        "logical_service": service_name,
        "namespace":       namespace,
        "components":      matched,
        "query_names":     query_names,
        "ambiguous":       ambiguous_names,
        "source":          source,
    }


# ── Deterministic matching ────────────────────────────────────────────────────

def _deterministic_match(
    dep_name: str,
    service_name: str,
    base: str,
    labels_map: dict,
    registry_services: dict,
) -> str | None:
    """
    Return match reason string if dep_name belongs to service_name, else None.
    Strict rules — no semantic guessing.
    """
    dep_lower = dep_name.lower()
    svc_lower = service_name.lower()
    base_lower = base.lower()

    # 1. Exact match
    if dep_lower == svc_lower:
        return "exact"

    # 2. Prefix-boundary: dep starts with base + "-"
    #    e.g. "order-service-api" starts with "order-service-"
    #    but "billing-service" does NOT start with "order-service-"
    if dep_lower.startswith(base_lower + "-"):
        # Extra guard: the suffix after base must be a known component suffix
        # OR the base must be long enough (>= 10 chars) to avoid false positives
        suffix = dep_lower[len(base_lower):]  # e.g. "-api"
        if suffix in _SUFFIX_TYPE_MAP or len(base_lower) >= 10:
            return f"prefix_boundary:{suffix}"

    # 3. Label match — app.kubernetes.io/name, app, service, component
    #    Guard: if the deployment is already its own canonical service in the
    #    registry, don't let another service claim it via label match.
    #    This prevents Helm umbrella labels from causing cross-contamination
    #    (e.g. config-service has label app.kubernetes.io/name=platform-api but is its own service).
    if dep_lower != svc_lower and dep_name in registry_services:
        pass  # skip label match — deployment owns itself
    else:
        labels = labels_map.get(dep_name, {})
        for label_key in ("app.kubernetes.io/name", "app", "service", "component"):
            label_val = (labels.get(label_key) or "").lower()
            if label_val and (label_val == svc_lower or label_val == base_lower):
                return f"label:{label_key}={label_val}"

    # 4. Registry mapping — canonical or k8s_and_prometheus
    #    Guard: skip if deployment is already its own canonical service
    if not (dep_lower != svc_lower and dep_name in registry_services):
        for canonical, row in registry_services.items():
            k8s = (row.get("k8s_and_prometheus") or "").lower()
            if k8s == dep_lower and (
                canonical.lower() == svc_lower
                or canonical.lower().startswith(base_lower + "-")
                or canonical.lower() == base_lower
            ):
                return f"registry:{canonical}"

    # 5. GitLab repo mapping — gitlab_service field
    #    Guard: same as above
    if not (dep_lower != svc_lower and dep_name in registry_services):
        for canonical, row in registry_services.items():
            gitlab = (row.get("gitlab_service") or "").lower()
            if gitlab and (gitlab == svc_lower or gitlab == base_lower):
                k8s = (row.get("k8s_and_prometheus") or "").lower()
                if k8s == dep_lower:
                    return f"gitlab_repo:{gitlab}"

    return None


# ── LLM classification ────────────────────────────────────────────────────────

def _llm_classify(
    service_name: str,
    base: str,
    candidates: list[str],
    labels_map: dict,
) -> list[dict]:
    """
    Ask LLM to classify unmatched deployments relative to the logical service.
    Returns list of classification dicts.
    Only called when deterministic matching left unmatched candidates.
    """
    if not candidates:
        return []

    try:
        from src.core.llm import invoke_bedrock_raw

        candidate_info = [
            {"name": n, "labels": labels_map.get(n, {})}
            for n in candidates[:30]  # cap to avoid huge prompts
        ]

        prompt = f"""You are classifying Kubernetes deployments relative to a logical service.

Logical service: "{service_name}" (base name: "{base}")

Candidate deployments to classify:
{json.dumps(candidate_info, indent=2)}

For each deployment, determine its relationship to the logical service.

STRICT RULES:
- You may only classify as "same_service_component" if there is clear evidence:
  * The deployment name starts with the base name followed by a hyphen
  * A label (app, app.kubernetes.io/name, service) matches the base name
  * The deployment is clearly a component of this service (api, worker, compute, gateway)
- Do NOT group by semantic similarity alone
- "order-service" is NOT related to "billing-service" unless labels confirm it
- If unsure, use "ambiguous" — do not force a match

Return ONLY a JSON array:
[
  {{
    "component": "order-service-api",
    "logical_service": "{service_name}",
    "relationship": "same_service_component",
    "confidence": 0.95,
    "reason": "prefix boundary match: starts with order-service-"
  }},
  {{
    "component": "some-other-service",
    "logical_service": null,
    "relationship": "unrelated",
    "confidence": 0.95,
    "reason": "no name/label relationship"
  }}
]

Valid relationship values: same_service_component | dependency | unrelated | ambiguous"""

        raw = invoke_bedrock_raw(prompt, max_tokens=2000)
        m = re.search(r'\[.*\]', raw, re.DOTALL)
        if not m:
            return []
        results = json.loads(m.group())
        logger.info(
            f"[component_resolver] llm_classified service={service_name} "
            f"candidates={len(candidates)} results={len(results)}"
        )
        return results
    except Exception as e:
        logger.warning(f"[component_resolver] llm_classify failed: {e}")
        return []


# ── Component builder ─────────────────────────────────────────────────────────

def _build_component(
    dep_name: str,
    namespace: str,
    inventory: dict,
    registry_services: dict,
    match_reason: str,
) -> dict:
    """Build a component dict from inventory + registry data."""
    # Find deployment entry in inventory (match by deploy_name or name)
    dep_entry = next(
        (d for d in inventory.get("deployments", [])
         if (d.get("deploy_name") or d["name"]) == dep_name),
        {}
    )
    labels = dep_entry.get("labels", inventory.get("labels", {}).get(dep_name, {}))
    containers = dep_entry.get("containers", [dep_name])

    # Determine component type from suffix
    comp_type: ComponentType = "unknown"
    dep_lower = dep_name.lower()
    for suffix, ctype in _SUFFIX_TYPE_MAP.items():
        if dep_lower.endswith(suffix):
            comp_type = ctype
            break

    # Look up repo_url from registry
    repo_url = ""
    gitlab_service = ""
    row = registry_services.get(dep_name, {})
    if row:
        gitlab_service = row.get("gitlab_service") or ""
        # Try to get repo URL from service_repos.json
        try:
            from src.integrations.gitlab.gitlab import _load_service_map
            svc_map = _load_service_map()
            repo_info = svc_map.get(gitlab_service, {})
            repo_url = repo_info.get("url", "") if isinstance(repo_info, dict) else ""
        except Exception:
            pass

    # Confidence based on match reason
    confidence = 0.95 if match_reason in ("exact", "registry_exact") else (
        0.90 if match_reason.startswith("prefix_boundary") else (
        0.85 if match_reason.startswith("label:") else (
        0.80 if match_reason.startswith("registry:") or match_reason.startswith("gitlab_repo:") else
        0.75
    )))

    return {
        "name":         dep_name,
        "type":         comp_type,
        "kind":         "deployment",
        "namespace":    namespace,
        "containers":   containers,
        "labels":       labels,
        "repo_url":     repo_url,
        "gitlab_service": gitlab_service,
        "confidence":   confidence,
        "match_reason": match_reason,
    }


# ── Registry-only fallback ────────────────────────────────────────────────────

def _resolve_from_registry_only(
    service_name: str,
    namespace: str,
    registry_services: dict,
) -> dict:
    """Fallback when inventory is empty — use registry rows only."""
    base = _strip_known_suffix(service_name)
    matched: list[dict] = []

    for canonical, row in registry_services.items():
        c_lower = canonical.lower()
        b_lower = base.lower()
        s_lower = service_name.lower()
        if c_lower == s_lower or c_lower.startswith(b_lower + "-") or c_lower == b_lower:
            comp_type: ComponentType = "unknown"
            for suffix, ctype in _SUFFIX_TYPE_MAP.items():
                if c_lower.endswith(suffix):
                    comp_type = ctype
                    break
            matched.append({
                "name":         canonical,
                "type":         comp_type,
                "kind":         "deployment",
                "namespace":    namespace,
                "containers":   [canonical],
                "labels":       {},
                "repo_url":     "",
                "gitlab_service": row.get("gitlab_service") or "",
                "confidence":   0.80,
                "match_reason": "registry_prefix",
            })

    query_names = [c["name"] for c in matched]

    # Always include the base service itself as a fallback query target
    if service_name not in query_names:
        query_names.append(service_name)

    logger.info(
        f"[component_resolver] registry_only service={service_name} "
        f"components={query_names}"
    )
    return {
        "logical_service": service_name,
        "namespace":       namespace,
        "components":      matched,
        "query_names":     query_names,
        "ambiguous":       [],
        "source":          "registry_only",
    }


# ── Helpers ───────────────────────────────────────────────────────────────────

def _belongs_to_other_service(dep_name: str, current_service: str, registry_services: dict) -> bool:
    """
    Return True if dep_name is clearly a component of a DIFFERENT canonical
    service in the registry (via prefix-boundary match with len >= 10).
    e.g. "order-service-api" belongs to "order-service"
         so it should not be sent as a candidate when resolving "reporting-api".
    """
    dep_lower = dep_name.lower()
    current_lower = current_service.lower()
    current_base = _strip_known_suffix(current_service).lower()
    for canonical in registry_services:
        c_lower = canonical.lower()
        # Skip the service we're currently resolving
        if c_lower == current_lower or c_lower == current_base:
            continue
        # Check if dep_name starts with this canonical + "-" and the canonical is long enough
        if len(c_lower) >= 10 and dep_lower.startswith(c_lower + "-"):
            return True
    return False


def _is_plausible_candidate(base: str, candidate: str) -> bool:
    """
    Fix #1: Pre-filter before LLM. A candidate is plausible only if it shares
    at least one normalised token with the base name, or starts with base + "-".

    Examples:
      base="order-service", candidate="order-service-api" → True  (prefix)
      base="order-service", candidate="billing-service"      → True  (shares plan, outcome)
      base="order-service", candidate="audience-management"         → False (no shared tokens)
      base="order-service", candidate="adminer"                     → False
    """
    b = base.lower()
    c = candidate.lower()
    if c.startswith(b + "-") or c == b:
        return True
    base_tokens = set(b.split("-")) - {"service", "api", "app", "svc"}
    cand_tokens = set(c.split("-")) - {"service", "api", "app", "svc"}
    return bool(base_tokens & cand_tokens)


def _strip_known_suffix(name: str) -> str:
    """Strip known component suffixes to get the base service name."""
    n = name.lower()
    for suffix in sorted(_SUFFIX_TYPE_MAP.keys(), key=len, reverse=True):
        if n.endswith(suffix):
            return name[: len(name) - len(suffix)]
    return name


def _load_registry_services(namespace: str) -> dict:
    try:
        from src.pipeline.service_registry import _load
        return _load().get(namespace, {}).get("services", {})
    except Exception as e:
        logger.warning(f"[component_resolver] registry load failed: {e}")
        return {}
