"""
Entity Resolution Node
========================
Resolves all service/domain names ONCE centrally before agents execute.
Uses: registry exact match → alias match → entity memory → fuzzy match.
Populates resolved_k8s_name, resolved_gcp_names, resolved_gitlab_name, resolved_namespace.
"""

import json
from difflib import SequenceMatcher
from pathlib import Path

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()

ENTITY_MEMORY_PATH = Path("artifacts/entity_memory/service_aliases.json")


@safe_node("entity_resolution", fallback={"entity_resolution_status": "missing", "entity_resolution_confidence": 0.0})
def entity_resolution_node(state: IncidentState) -> dict:
    # Pipeline failure queries don't need service resolution — the pipeline node handles everything
    intent = state.get("router_classified_intent", "")
    if intent == "pipeline_failure":
        logger.info("[entity_resolution] pipeline_failure intent — skipping service resolution")
        return {
            "entity_resolution_status": "skipped",
            "entity_resolution_confidence": 1.0,
            "canonical_service_name": "",
            "unresolved_service_allowed": True,
        }

    parsed = state.get("parsed_input", {}) or {}
    raw_service_input = parsed.get("_raw_service_input", "")
    llm_service = parsed.get("service_name", "unknown")
    namespace = state.get("resolved_namespace", "") or parsed.get("namespace", "")
    if namespace == "unknown":
        namespace = ""

    # Collect repo context from parsed_input AND chat history
    repo_url, repo_slug = _extract_repo_from_context(parsed, state)
    if repo_url:
        logger.info(f"[context_resolution] repo_url={repo_url}")
        logger.info(f"[context_resolution] repo_slug={repo_slug}")

    # Priority: explicit service_name > repo_slug as candidate
    service_input = raw_service_input or (llm_service if llm_service != "unknown" else "") or ""

    if not service_input or service_input == "unknown":
        if repo_slug:
            service_input = repo_slug
            logger.info(f"[entity_resolution] source=repo_url candidate={repo_slug}")
        else:
            # If trace_id is present, allow bypass — GCP agent can look up trace directly
            trace_ids = parsed.get("trace_id") or []
            if trace_ids:
                logger.info(f"[entity_resolution] trace_id_only query, bypassing service resolution trace_ids={trace_ids}")
                return {
                    "entity_resolution_status": "trace_only",
                    "entity_resolution_confidence": 1.0,
                    "entity_confirmation_required": False,
                    "unresolved_service_allowed": True,
                    "service_resolution_source": "trace_id",
                    "original_user_service_input": "",
                    "parsed_input": parsed,
                }
            logger.info("[ENTITY RESOLUTION] No service name provided")
            return {
                "entity_resolution_status": "missing",
                "entity_resolution_confidence": 0.0,
                "entity_confirmation_required": True,
                "unresolved_service_allowed": False,
                "service_resolution_source": "none",
                "original_user_service_input": "",
            }

    logger.info(f"[ENTITY RESOLUTION] input='{service_input}' namespace={namespace}")

    # Check user-specific alias first
    user_aliases = state.get("user_service_aliases", {}) or {}
    user_alias = user_aliases.get(service_input.lower().strip())
    if user_alias:
        logger.info(f"[USER ALIAS MATCH] '{service_input}' -> '{user_alias['canonical_service_name']}'")
        canonical = user_alias["canonical_service_name"]
        parsed["service_name"] = canonical
        parsed["k8s_name"] = user_alias.get("resolved_k8s_name", canonical)
        parsed["gcp_names"] = user_alias.get("resolved_gcp_names", [])
        parsed["gitlab_service"] = user_alias.get("resolved_gitlab_name", "")
        return {
            "parsed_input": parsed,
            "canonical_service_name": canonical,
            "resolved_k8s_name": user_alias.get("resolved_k8s_name", canonical),
            "resolved_gcp_names": user_alias.get("resolved_gcp_names", []),
            "resolved_gitlab_name": user_alias.get("resolved_gitlab_name", ""),
            "resolved_namespace": namespace,
            "entity_resolution_confidence": 0.95,
            "entity_resolution_status": "resolved",
            "entity_candidates": [],
            "entity_confirmation_required": False,
            "entity_resolution_reason": "user_alias_match",
            "service_resolution_source": "alias",
            "unresolved_service_allowed": False,
            "repo_url": repo_url,
            "repo_slug": repo_slug,
            "original_user_service_input": service_input,
        }

    # Resolution cascade on explicit service_name
    result = _resolve_cascade(service_input, namespace)

    # Fallback: try other namespaces if primary namespace has no match
    if result["status"] in ("missing", "ambiguous"):
        result, namespace = _try_other_namespaces(service_input, namespace, result)

    # Fallback: retry with repo_slug if service_name didn't resolve
    if result["status"] in ("missing", "ambiguous") and repo_slug and repo_slug != service_input:
        logger.info(f"[entity_resolution] fallback_from_repo_slug={repo_slug}")
        slug_result = _resolve_cascade(repo_slug, namespace)
        if slug_result["status"] == "resolved":
            result = slug_result
        elif slug_result.get("candidates"):
            # Merge candidates from both attempts
            existing_canonicals = {c["canonical"] for c in result.get("candidates", [])}
            for c in slug_result["candidates"]:
                if c["canonical"] not in existing_canonicals:
                    result.setdefault("candidates", []).append(c)

    # Determine resolution source and unresolved_service_allowed
    unresolved_service_allowed = False
    service_resolution_source = "registry"

    if result["status"] == "missing" and repo_url:
        # Not in registry but repo URL present — allow code agent investigation
        unresolved_service_allowed = True
        service_resolution_source = "repo_url"
        result = {
            "status": "repo_only",
            "confidence": 0.65,
            "reason": "gitlab_url_slug",
            "canonical": repo_slug,
            "k8s_name": repo_slug,
            "gcp_names": [],
            "gitlab_service": repo_slug,
            "namespace": namespace,
            "candidates": [],
        }
        logger.info(f"[entity_resolution] unresolved_but_repo_available=True slug={repo_slug}")
    elif result["status"] == "resolved":
        if result["reason"] in ("exact_canonical_match", "exact_k8s_match", "exact_gcp_match", "exact_gitlab_match", "exact_column_match"):
            service_resolution_source = "registry"
        elif result["reason"] in ("learned_memory_match", "user_alias_match"):
            service_resolution_source = "alias"
        elif result["reason"] == "gitlab_url_slug":
            service_resolution_source = "repo_url"
        else:
            service_resolution_source = "conversation"

    candidates = result.get("candidates", [])[:5]
    logger.info(f"[entity_resolution] candidates={[c['canonical'] for c in candidates]}")
    logger.info(f"[entity_resolution] selected={result.get('canonical', '')} confidence={result.get('confidence', 0):.2f} reason={result.get('reason', '')}")

    # Populate parsed_input and upsert service context
    if result["status"] in ("resolved", "repo_only"):
        parsed["service_name"] = result["canonical"]
        parsed["k8s_name"] = result["k8s_name"]
        parsed["gcp_names"] = result["gcp_names"]
        parsed["gitlab_service"] = result["gitlab_service"]
        if repo_url:
            parsed["repo_url"] = repo_url
            parsed["repo_slug"] = repo_slug
        if result["namespace"]:
            parsed["namespace"] = result["namespace"]

        # Upsert per-service context so downstream nodes can resolve namespace per service
        from src.core.service_context import upsert_service_context
        upsert_service_context(
            state,
            service_name=result["canonical"],
            namespace=result.get("namespace") or namespace,
            repo_slug=repo_slug or result.get("gitlab_service", ""),
            repo_url=repo_url,
            source=service_resolution_source,
            confidence=result["confidence"],
        )

    return {
        "parsed_input": parsed,
        "canonical_service_name": result.get("canonical", ""),
        "resolved_k8s_name": result.get("k8s_name", ""),
        "resolved_gcp_names": result.get("gcp_names", []),
        "resolved_gitlab_name": result.get("gitlab_service", ""),
        "resolved_namespace": result.get("namespace", namespace),
        "entity_resolution_confidence": result["confidence"],
        "entity_resolution_status": result["status"],
        "entity_candidates": candidates,
        "entity_confirmation_required": result["status"] in ("ambiguous", "missing"),
        "entity_resolution_reason": result["reason"],
        "service_resolution_source": service_resolution_source,
        "unresolved_service_allowed": unresolved_service_allowed,
        "repo_url": repo_url,
        "repo_slug": repo_slug,
        "original_user_service_input": service_input,
    }


# Trace hook — called after entity resolution returns
def _trace_entity_resolution_hook(state: dict, result_data: dict) -> None:
    """Fire-and-forget trace hook for entity resolution."""
    try:
        from src.observability.trace_hooks import trace_entity_resolution
        trace_state = dict(state)
        trace_state.update(result_data)
        trace_entity_resolution(trace_state)
    except Exception:
        pass


def _extract_repo_from_context(parsed: dict, state: dict) -> tuple[str, str]:
    """Extract repo_url and repo_slug from parsed_input or chat history."""
    from src.graph.nodes.parser_input import _extract_repo_url

    # Already extracted by parser
    if parsed.get("repo_url"):
        return parsed["repo_url"], parsed.get("repo_slug", "")

    # Scan chat history for URLs in previous messages
    chat_history = state.get("chat_history") or []
    for msg in reversed(chat_history[-6:]):
        text = ""
        if isinstance(msg, dict):
            text = msg.get("content") or msg.get("text") or ""
        elif isinstance(msg, str):
            text = msg
        if "http" in text.lower():
            url, slug = _extract_repo_url(text)
            if url:
                logger.info(f"[context_resolution] previous_query={text[:80]}")
                return url, slug

    return "", ""


def _try_other_namespaces(service_input: str, primary_namespace: str, current_result: dict) -> tuple[dict, str]:
    """Try all registry namespaces when primary namespace has no match."""
    try:
        from src.pipeline.service_registry import _load
        registry = _load()
        for ns_key in registry:
            if ns_key.startswith("_") or ns_key == primary_namespace:
                continue
            if not isinstance(registry[ns_key], dict) or "services" not in registry[ns_key]:
                continue
            alt_result = _resolve_cascade(service_input, ns_key)
            if alt_result["status"] == "resolved":
                logger.info(f"[entity_resolution] cross-namespace match: {service_input} found in {ns_key} (primary was {primary_namespace})")
                return alt_result, ns_key
    except Exception as e:
        logger.warning(f"[entity_resolution] cross-namespace fallback failed: {e}")
    return current_result, primary_namespace


def _resolve_cascade(service_input: str, namespace: str) -> dict:
    """Resolution order: exact registry → entity memory → LLM/fuzzy (requires confirmation)."""

    # 1. Exact registry column scan (deterministic, no LLM)
    result = _try_registry_exact(service_input, namespace)
    if result:
        return result

    # 2. Entity memory (previously user-confirmed)
    result = _try_entity_memory(service_input)
    if result:
        return result

    # 3. LLM registry resolve (suggests, requires confirmation)
    result = _try_llm_resolve(service_input, namespace)
    if result:
        return result

    # 4. Fuzzy match (suggests, requires confirmation)
    result = _try_fuzzy_match(service_input, namespace)
    if result:
        return result

    # 5. Unresolved
    return {
        "status": "missing",
        "confidence": 0.0,
        "reason": "no_match_found",
        "canonical": "",
        "k8s_name": "",
        "gcp_names": [],
        "gitlab_service": "",
        "namespace": namespace,
        "candidates": [],
    }


def _try_registry_exact(service_input: str, namespace: str) -> dict | None:
    """Try exact match via service_registry column scan only (no LLM)."""
    try:
        from src.pipeline.service_registry import _all_rows, _scan_columns

        rows = _all_rows(namespace)
        if not rows:
            return None

        row = _scan_columns(service_input, rows)
        if not row:
            return None

        canonical = row.get("canonical", service_input)

        # Determine exact match type
        if canonical.lower() == service_input.lower():
            confidence = 1.0
            reason = "exact_canonical_match"
        elif (row.get("k8s_and_prometheus") or "").lower() == service_input.lower():
            confidence = 0.95
            reason = "exact_k8s_match"
        elif any(g.lower() == service_input.lower() for g in row.get("gcp", [])):
            confidence = 0.95
            reason = "exact_gcp_match"
        elif (row.get("gitlab_service") or "").lower() == service_input.lower():
            confidence = 0.95
            reason = "exact_gitlab_match"
        else:
            confidence = 0.90
            reason = "exact_column_match"

        return {
            "status": "resolved",
            "confidence": confidence,
            "reason": reason,
            "canonical": canonical,
            "k8s_name": row.get("k8s_and_prometheus", canonical),
            "gcp_names": row.get("gcp", []) or [],
            "gitlab_service": row.get("gitlab_service", "") or "",
            "namespace": row.get("namespace", namespace),
            "candidates": [],
        }
    except Exception as e:
        logger.warning(f"[ENTITY RESOLUTION] Registry lookup failed: {e}")
    return None


def _try_entity_memory(service_input: str) -> dict | None:
    """Check learned entity memory for a previous user-confirmed mapping."""
    memory = _load_entity_memory()
    key = service_input.lower().strip()

    entry = memory.get(key)
    if entry:
        entry["times_used"] = entry.get("times_used", 0) + 1
        _save_entity_memory(memory)
        return {
            "status": "resolved",
            "confidence": 0.95,
            "reason": "learned_memory_match",
            "canonical": entry["canonical_service_name"],
            "k8s_name": entry.get("resolved_k8s_name", entry["canonical_service_name"]),
            "gcp_names": entry.get("resolved_gcp_names", []),
            "gitlab_service": entry.get("resolved_gitlab_name", ""),
            "namespace": entry.get("resolved_namespace", ""),
            "candidates": [],
        }
    return None


def _try_llm_resolve(service_input: str, namespace: str) -> dict | None:
    """Use registry's LLM resolve. Returns as 'llm_match' — requires confirmation."""
    try:
        from src.pipeline.service_registry import resolve, _scan_columns, _all_rows

        # Only call resolve() if exact scan didn't match (avoid re-scanning)
        rows = _all_rows(namespace)
        if not rows:
            return None

        # resolve() includes LLM fallback internally
        row = resolve(service_input, namespace)
        if not row:
            return None

        canonical = row.get("canonical", service_input)
        logger.info(f"[ENTITY RESOLUTION] LLM suggested: '{service_input}' -> '{canonical}'")

        return {
            "status": "resolved",
            "confidence": 0.80,
            "reason": "llm_match",
            "canonical": canonical,
            "k8s_name": row.get("k8s_and_prometheus", canonical),
            "gcp_names": row.get("gcp", []) or [],
            "gitlab_service": row.get("gitlab_service", "") or "",
            "namespace": row.get("namespace", namespace),
            "candidates": [],
        }
    except Exception as e:
        logger.warning(f"[ENTITY RESOLUTION] LLM resolve failed: {e}")
    return None


def _try_fuzzy_match(service_input: str, namespace: str) -> dict | None:
    """Fuzzy match against all registry canonical names."""
    try:
        from src.pipeline.service_registry import _all_rows
        rows = _all_rows(namespace)
        if not rows:
            return None

        input_lower = service_input.lower().replace("-", "").replace("_", "")
        candidates = []

        for canonical, row in rows.items():
            # Compare against canonical, k8s, gitlab names
            names_to_check = [
                canonical,
                row.get("k8s_and_prometheus", ""),
                row.get("gitlab_service", ""),
            ] + (row.get("gcp", []) or [])

            best_ratio = 0.0
            for name in names_to_check:
                if not name:
                    continue
                name_normalized = name.lower().replace("-", "").replace("_", "")
                ratio = SequenceMatcher(None, input_lower, name_normalized).ratio()
                best_ratio = max(best_ratio, ratio)

            if best_ratio >= 0.6:
                candidates.append({
                    "canonical": canonical,
                    "k8s_name": row.get("k8s_and_prometheus", canonical),
                    "gcp_names": row.get("gcp", []),
                    "gitlab_service": row.get("gitlab_service", ""),
                    "namespace": row.get("namespace", namespace),
                    "similarity": round(best_ratio, 3),
                })

        candidates.sort(key=lambda x: x["similarity"], reverse=True)

        if not candidates:
            return None

        top = candidates[0]
        confidence = min(0.85, top["similarity"])

        if confidence >= 0.65 and len(candidates) == 1:
            # Single fuzzy match — suggest but require confirmation
            return {
                "status": "resolved",
                "confidence": confidence,
                "reason": "fuzzy_match",
                "canonical": top["canonical"],
                "k8s_name": top["k8s_name"],
                "gcp_names": top["gcp_names"],
                "gitlab_service": top["gitlab_service"],
                "namespace": top["namespace"],
                "candidates": candidates[:5],
            }

        logger.info(f"[ENTITY AMBIGUOUS] {len(candidates)} candidates for '{service_input}'")
        return {
            "status": "ambiguous",
            "confidence": confidence,
            "reason": "fuzzy_match",
            "canonical": top["canonical"],
            "k8s_name": top["k8s_name"],
            "gcp_names": top["gcp_names"],
            "gitlab_service": top["gitlab_service"],
            "namespace": top["namespace"],
            "candidates": candidates[:5],
        }

    except Exception as e:
        logger.warning(f"[ENTITY RESOLUTION] Fuzzy match failed: {e}")
    return None


def _load_entity_memory() -> dict:
    if not ENTITY_MEMORY_PATH.exists():
        return {}
    try:
        return json.loads(ENTITY_MEMORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_entity_memory(memory: dict) -> None:
    try:
        ENTITY_MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        ENTITY_MEMORY_PATH.write_text(json.dumps(memory, indent=2), encoding="utf-8")
    except Exception:
        pass
