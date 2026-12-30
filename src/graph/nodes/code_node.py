import json
from concurrent.futures import ThreadPoolExecutor, as_completed

from src.agents.code import synthesize_code_finding
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.graph.utils.compact_context import compact_context
from src.graph.utils.node_tracking import already_completed, mark_completed
from src.state.incident_state import IncidentState

logger = get_logger()

# Max chars per code search result sent to LLM
_MAX_SEARCH_CHARS = 3000
# Max chars per MR diff sent to LLM
_MAX_DIFF_CHARS = 4000
# Max chars for TOC/structure
_MAX_TOC_CHARS = 2000
# Base queries always searched (high-value for any incident)
_BASE_QUERIES = ["exception", "retry", "deployment"]

# Symptom-to-query mapping: signals found by GCP/K8s nodes trigger targeted searches
_SYMPTOM_QUERIES: dict[str, list[str]] = {
    "oom":          ["memory", "buffer", "cache size", "allocation"],
    "timeout":      ["timeout", "deadline", "context cancel"],
    "grpc":         ["grpc", "channel", "stub", "metadata"],
    "auth":         ["auth", "token", "credential", "permission"],
    "probe":        ["probe", "health", "readiness", "liveness"],
    "connection":   ["connection", "pool", "socket", "disconnect"],
    "restart":      ["init", "startup", "bootstrap", "graceful shutdown"],
    "consumer":     ["consumer", "rabbitmq", "kafka", "queue", "subscriber"],
    "cpu":          ["thread", "goroutine", "async", "concurrency"],
    "5xx":          ["error handler", "status code", "response", "middleware"],
    "latency":      ["timeout", "slow", "batch", "pagination"],
    "crash":        ["panic", "fatal", "signal", "segfault"],
    "db":           ["database", "query", "transaction", "connection pool"],
}

# Max total search queries to avoid excessive API calls
_MAX_SEARCH_QUERIES = 12


@safe_node("code", fallback={"code_findings": {}})
def code_node(state: IncidentState) -> dict:
    if already_completed(state, "code"):
        return {}
    
    try:
        from src.core.data_events import emit_finding
        service = state.get("parsed_input", {}).get("service_name", "unknown")
        emit_finding({
            "title": "Analyzing recent code changes and deployments",
            "description": "Searching GitLab for recent MRs, diffs, and deployment config",
            "severity": "info",
            "service": service,
        })
    except Exception:
        pass

    parsed = state.get("parsed_input", {}) or {}
    service      = parsed.get("service_name", "unknown")
    gitlab_name  = state.get("resolved_gitlab_name") or parsed.get("gitlab_service", "") or service
    namespace    = state.get("resolved_namespace") or parsed.get("namespace") or state.get("user_default_namespace") or ""
    time_range   = parsed.get("time_range", "30m")
    repo_url_hint  = parsed.get("repo_url") or state.get("repo_url", "")
    repo_slug_hint = parsed.get("repo_slug") or state.get("repo_slug", "")

    # Fix #4: use component resolution to target the correct repo.
    # Prefer the compute/worker component repo for worker investigations,
    # prefer the api component repo for API investigations.
    component_resolution = state.get("component_resolution") or {}
    resolved_components = component_resolution.get("components") or []
    if resolved_components and not repo_url_hint:
        # Pick the most relevant component: prefer the one matching the queried service
        target_comp = next(
            (c for c in resolved_components if c.get("name") == service),
            resolved_components[0],
        )
        if target_comp.get("repo_url") and not repo_url_hint:
            repo_url_hint = target_comp["repo_url"]
        if target_comp.get("gitlab_service") and not gitlab_name:
            gitlab_name = target_comp["gitlab_service"]
        logger.info(
            f"[code_node] component_resolved repo={repo_url_hint} "
            f"gitlab={gitlab_name} component={target_comp.get('name')} "
            f"type={target_comp.get('type')}"
        )

    # ── Auto-register repo from URL ───────────────────────────────────────────
    if repo_url_hint:
        try:
            from src.integrations.gitlab.gitlab import get_repo_for_service, add_service_repo
            from src.core.service_context import upsert_service_context
            lookup_name = gitlab_name or repo_slug_hint or service
            if not get_repo_for_service(lookup_name):
                add_service_repo(lookup_name, repo_url_hint)
                logger.info(f"[code_node] auto-registered repo: {lookup_name} -> {repo_url_hint}")
                gitlab_name = lookup_name
            upsert_service_context(
                state, service_name=lookup_name,
                repo_url=repo_url_hint, repo_slug=repo_slug_hint or lookup_name,
                source="repo_url", confidence=0.80,
            )
        except Exception:
            pass

    # ── Discover CI/CD companion repo ─────────────────────────────────────────
    cicd_repo_url = ""
    cicd_gitlab_name = ""
    try:
        from src.integrations.gitlab.gitlab import get_repo_for_service, _auto_discover_if_missing
        for suffix in ("-cd", "-ci", "-deploy", "-helm"):
            candidate = (repo_slug_hint or gitlab_name or service) + suffix
            config = get_repo_for_service(candidate) or _auto_discover_if_missing(candidate)
            if config:
                cicd_repo_url    = config.get("repo_url", "")
                cicd_gitlab_name = candidate
                logger.info(f"[code_node] found cicd repo: {candidate} -> {cicd_repo_url}")
                break
    except Exception:
        pass

    errors: list[str] = []

    # ── Build symptom-aware search queries ────────────────────────────────────
    search_queries = _build_search_queries(state)
    logger.info(f"[code_node] symptom_queries={search_queries}")

    # ── Load service profile (cached context about tech stack, failure modes) ──
    service_profile_context = ""
    try:
        from src.pipeline.service_profiler import get_profile_context_for_agent
        service_profile_context = get_profile_context_for_agent(gitlab_name or service)
        if service_profile_context:
            logger.info(f"[code_node] service_profile loaded for {gitlab_name or service}")
    except Exception:
        pass

    # ── Extract incident time for MR scoping ────────────────────────────────
    _tw = state.get("time_window") or {}
    _incident_start = _tw.get("start_time", "")
    _incident_end = _tw.get("end_time", "")
    if not _incident_start:
        # Fallback to parsed_input
        _incident_start = parsed.get("incident_time", "")
        _incident_end = parsed.get("incident_end_time", "")

    # ── Parallel GitLab data collection ───────────────────────────────────────
    raw = _collect_parallel(gitlab_name, cicd_gitlab_name, errors, search_queries, _incident_start, _incident_end)

    # ── Code Diff Impact Analysis (LLM-powered) ──────────────────────────────
    diff_analysis_result = None
    if raw.get("mr_diffs"):
        try:
            from src.intelligence.code_diff.analyzer import (
                analyze_mr_diffs_for_incident,
                format_diff_analysis_for_rca,
            )
            diff_analysis_result = analyze_mr_diffs_for_incident(
                mr_diffs=raw["mr_diffs"],
                service_name=service,
                state=state,
            )
            if diff_analysis_result and diff_analysis_result.analyzed_count > 0:
                logger.info(
                    f"[code_node] diff_analysis: {diff_analysis_result.analyzed_count} MRs analyzed, "
                    f"high_risk={len(diff_analysis_result.high_risk_mrs)}, "
                    f"medium_risk={len(diff_analysis_result.medium_risk_mrs)}, "
                    f"overall_confidence={diff_analysis_result.overall_confidence:.2f}"
                )
        except Exception as e:
            logger.warning(f"[code_node] diff_analysis failed: {e}")
            errors.append(f"diff_analysis: {e}")

    # ── Compress evidence before sending to LLM ───────────────────────────────
    compressed = _compress_evidence(raw, service, gitlab_name, namespace, time_range,
                                    repo_url_hint, cicd_repo_url, cicd_gitlab_name, errors)

    # ── Inject diff analysis into compressed evidence ────────────────────────
    if diff_analysis_result and (diff_analysis_result.high_risk_mrs or diff_analysis_result.medium_risk_mrs):
        compressed["code_diff_analysis"] = {
            "analyzed_count": diff_analysis_result.analyzed_count,
            "overall_confidence": diff_analysis_result.overall_confidence,
            "summary": diff_analysis_result.summary,
            "high_risk": [
                {
                    "mr_iid": r.mr_iid,
                    "mr_title": r.mr_title,
                    "confidence": r.confidence,
                    "risk_patterns": r.risk_patterns,
                    "explanation": r.explanation,
                    "estimated_impact": r.estimated_impact,
                    "affected_paths": r.affected_paths[:5],
                }
                for r in diff_analysis_result.high_risk_mrs
            ],
            "medium_risk": [
                {
                    "mr_iid": r.mr_iid,
                    "mr_title": r.mr_title,
                    "confidence": r.confidence,
                    "risk_patterns": r.risk_patterns,
                    "explanation": r.explanation,
                }
                for r in diff_analysis_result.medium_risk_mrs
            ],
        }

    # ── Risk signal detection (in code, not LLM) ──────────────────────────────
    text_blob = json.dumps(compressed).lower()
    risk_signals = [
        label for pattern, label in {
            "grpc":       "gRPC-related changes detected",
            "timeout":    "timeout-related logic detected",
            "retry":      "retry logic changes detected",
            "auth":       "authentication-related changes detected",
            "memory":     "memory-related logic detected",
            "deployment": "deployment/config changes detected",
            "probe":      "probe-related configuration detected",
            "connection": "connection handling changes detected",
            "exception":  "exception handling changes detected",
        }.items()
        if pattern in text_blob
    ]
    compressed["risk_signals"] = risk_signals

    # ── Synthesize ────────────────────────────────────────────────────────────
    cicd_context = (
        f"CI/CD repo: {cicd_gitlab_name} ({cicd_repo_url}). "
        "Check namespace declarations, Helm values, resource limits, and env config. "
        "Identify which namespace the service is deployed to."
        if cicd_gitlab_name else
        "No CI/CD repo found. Infer deployment namespace from available evidence."
    )

    result = synthesize_code_finding(
        task=(
            f"Investigate recent code changes and deployment configuration for "
            f"service={service}, namespace={namespace}. "
            "Analyze merge requests, diffs, deployment changes, "
            "timeout logic, grpc logic, retry handling, "
            "authentication changes, probe configuration, and risky code paths. "
            f"{cicd_context} "
            "Identify whether recent code changes or deployment config could "
            "explain the incident symptoms. "
            "If CI/CD namespace config is available, state which namespace the service runs in."
            + (
                f"\n\nIMPORTANT — Code Diff Impact Analysis has identified risky changes:\n"
                f"{diff_analysis_result.summary}\n"
                "Use this analysis to strengthen your findings about code-related root causes."
                if diff_analysis_result and diff_analysis_result.summary
                else ""
            )
        ),
        context=compact_context(state) + ("\n\n" + service_profile_context if service_profile_context else ""),
        tool_evidence=json.dumps(compressed, default=str),
    )

    # Build return dict with diff analysis included for downstream nodes
    return_dict = {
        "code_findings": result.model_dump(),
        "completed_nodes": mark_completed(state, "code"),
    }
    
    # Pass diff analysis to state for draft_rca to use
    if diff_analysis_result and diff_analysis_result.analyzed_count > 0:
        return_dict["code_diff_analysis"] = diff_analysis_result.model_dump()

    return return_dict


# ── Parallel collection ───────────────────────────────────────────────────────

def _build_search_queries(state: IncidentState) -> list[str]:
    """Pick code search queries based on signals already found by GCP/K8s nodes."""
    # Collect text from upstream findings
    signals_text = ""
    for key in ("gcp_findings", "k8s_findings", "raw_gcp_evidence", "raw_k8s_evidence"):
        val = state.get(key)
        if val:
            signals_text += json.dumps(val, default=str).lower() + " "

    # Also check parsed symptoms
    parsed = state.get("parsed_input", {}) or {}
    for s in parsed.get("symptoms", []):
        signals_text += s.lower() + " "

    # Match symptoms to targeted queries
    matched: list[str] = []
    for symptom, queries in _SYMPTOM_QUERIES.items():
        if symptom in signals_text:
            matched.extend(queries)

    # Deduplicate, prepend base queries
    seen: set[str] = set()
    result: list[str] = []
    for q in _BASE_QUERIES + matched:
        if q not in seen:
            seen.add(q)
            result.append(q)

    return result[:_MAX_SEARCH_QUERIES]


def _collect_parallel(gitlab_name: str, cicd_gitlab_name: str, errors: list, search_queries: list[str], incident_start: str = "", incident_end: str = "") -> dict:
    """Fire all GitLab calls in parallel. Returns raw results dict.
    
    incident_start/incident_end: ISO 8601 strings for time-scoped MR lookup.
    If provided, fetches MRs merged around the incident time (48h before → incident end).
    If not provided, fetches the 5 most recent merged MRs.
    """
    raw: dict = {
        "repo": None, "service_structure": None, "service_toc": None,
        "recent_mrs": None, "mr_diffs": [],
        "code_search": {}, "cicd_toc": None, "cicd_namespace_config": {},
    }

    tasks: dict[str, callable] = {}

    # Repo lookup
    tasks["repo"] = lambda: _get_repo(gitlab_name)
    # Structure + TOC
    tasks["service_structure"] = lambda: _get_structure(gitlab_name)
    tasks["service_toc"]       = lambda: _get_toc(gitlab_name)
    # Recent MRs — time-scoped if incident window available
    tasks["recent_mrs"] = lambda: _get_recent_mrs(gitlab_name, incident_start, incident_end)
    # Code searches — symptom-aware, all in parallel
    for q in search_queries:
        tasks[f"search_{q}"] = lambda q=q: _search_code(gitlab_name, q)
    # CI/CD
    if cicd_gitlab_name:
        tasks["cicd_toc"] = lambda: _get_toc(cicd_gitlab_name)
        for q in ("namespace", "resources", "limits", "env", "values"):
            tasks[f"cicd_{q}"] = lambda q=q: _search_code(cicd_gitlab_name, q)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(fn): key for key, fn in tasks.items()}
        for future in as_completed(futures):
            key = futures[future]
            try:
                result = future.result()
                if key.startswith("search_"):
                    q = key[len("search_"):]
                    raw["code_search"][q] = result
                elif key.startswith("cicd_") and key != "cicd_toc":
                    q = key[len("cicd_"):]
                    raw["cicd_namespace_config"][q] = result
                else:
                    raw[key] = result
            except Exception as e:
                errors.append(f"{key} failed: {e}")

    # MR diffs — parallel after MRs are fetched (need MR IDs first)
    if isinstance(raw.get("recent_mrs"), list):
        mr_diff_futures = {}
        with ThreadPoolExecutor(max_workers=3) as diff_pool:
            for mr in raw["recent_mrs"][:3]:
                mr_id = mr.get("iid") or mr.get("id")
                if not mr_id:
                    continue
                mr_diff_futures[diff_pool.submit(_get_mr_diff, gitlab_name, mr_id)] = mr
            for future in as_completed(mr_diff_futures):
                mr = mr_diff_futures[future]
                mr_id = mr.get("iid") or mr.get("id")
                try:
                    diff = future.result()
                    raw["mr_diffs"].append({
                        "mr_id": mr_id,
                        "title": mr.get("title"),
                        "author": mr.get("author"),
                        "merged_at": mr.get("merged_at") or mr.get("updated_at", ""),
                        "diff": diff,
                    })
                except Exception as e:
                    errors.append(f"fetch_mr_diff MR {mr_id}: {e}")

    return raw


# ── Evidence compression ──────────────────────────────────────────────────────

def _compress_evidence(
    raw: dict,
    service: str, gitlab_name: str, namespace: str, time_range: str,
    repo_url: str, cicd_repo_url: str, cicd_gitlab_name: str,
    errors: list,
) -> dict:
    """
    Compress raw GitLab data before sending to LLM.
    Never passes full file contents — only summaries and relevant excerpts.
    """
    compressed: dict = {
        "service": service,
        "gitlab_name": gitlab_name,
        "namespace": namespace,
        "time_range": time_range,
        "repo_url": repo_url,
        "cicd_repo_url": cicd_repo_url,
        "cicd_gitlab_name": cicd_gitlab_name,
        "errors": errors[:5],
    }

    # Repo config — just the URL and branch, not full content
    repo = raw.get("repo")
    if isinstance(repo, dict):
        compressed["repo"] = {
            "repo_url": repo.get("repo_url", ""),
            "branch": repo.get("branch", "main"),
        }

    # Structure — truncate to max chars
    structure = raw.get("service_structure") or ""
    compressed["service_structure_summary"] = str(structure)[:_MAX_TOC_CHARS]

    # TOC — truncate
    toc = raw.get("service_toc") or ""
    compressed["service_toc_summary"] = str(toc)[:_MAX_TOC_CHARS]

    # Recent MRs — titles + authors only, no full content
    recent_mrs = raw.get("recent_mrs")
    if isinstance(recent_mrs, list):
        compressed["recent_mrs"] = [
            {
                "mr_id": mr.get("iid") or mr.get("id"),
                "title": mr.get("title", ""),
                "author": mr.get("author", ""),
                "date": mr.get("merged_at") or mr.get("updated_at", ""),
            }
            for mr in recent_mrs[:5]
        ]
    elif isinstance(recent_mrs, str):
        compressed["recent_mrs_summary"] = recent_mrs[:2000]

    # MR diffs — truncate each diff
    compressed["mr_diffs"] = [
        {
            "mr_id": d.get("mr_id"),
            "title": d.get("title", ""),
            "author": d.get("author", ""),
            "diff_excerpt": str(d.get("diff", ""))[:_MAX_DIFF_CHARS],
        }
        for d in raw.get("mr_diffs", [])
    ]

    # Code search — only non-empty results, truncated
    code_search_summary: dict = {}
    for q, result in raw.get("code_search", {}).items():
        text = str(result or "")
        if text and "no relevant" not in text.lower() and "could not" not in text.lower():
            code_search_summary[q] = text[:_MAX_SEARCH_CHARS]
    compressed["code_search"] = code_search_summary

    # CI/CD namespace config — truncated
    cicd_config: dict = {}
    for q, result in raw.get("cicd_namespace_config", {}).items():
        text = str(result or "")
        if text and "no relevant" not in text.lower():
            cicd_config[q] = text[:_MAX_SEARCH_CHARS]
    if cicd_config:
        compressed["cicd_namespace_config"] = cicd_config

    # CI/CD TOC
    cicd_toc = raw.get("cicd_toc") or ""
    if cicd_toc:
        compressed["cicd_toc_summary"] = str(cicd_toc)[:_MAX_TOC_CHARS]

    return compressed


# ── Individual GitLab call wrappers ───────────────────────────────────────────

def _get_repo(gitlab_name: str):
    from src.integrations.gitlab.gitlab import get_repo_for_service
    return get_repo_for_service(gitlab_name)

def _get_structure(gitlab_name: str):
    from src.integrations.gitlab.gitlab import get_service_structure
    return get_service_structure.invoke({"service_name": gitlab_name})

def _get_toc(gitlab_name: str):
    from src.integrations.gitlab.gitlab import get_service_toc
    return get_service_toc.invoke({"service_name": gitlab_name})

def _get_recent_mrs(gitlab_name: str, incident_start: str = "", incident_end: str = ""):
    from src.integrations.gitlab.gitlab import search_recent_mrs
    from datetime import datetime, timedelta, timezone
    
    params = {"service_name": gitlab_name, "state": "merged", "limit": 10}
    
    # If incident time is available, scope MR search to 48h before → incident end
    if incident_start:
        try:
            ts = incident_start.strip().replace("Z", "+00:00")
            start_dt = datetime.fromisoformat(ts).astimezone(timezone.utc)
            lookback_start = start_dt - timedelta(hours=48)
            params["created_after"] = lookback_start.strftime("%Y-%m-%dT%H:%M:%SZ")
            if incident_end:
                params["created_before"] = incident_end
            # Increase limit since we have a narrower window
            params["limit"] = 20
        except Exception:
            pass  # fall back to default (no date filter)
    
    return search_recent_mrs.invoke(params)

def _get_mr_diff(gitlab_name: str, mr_id):
    from src.integrations.gitlab.gitlab import fetch_mr_diff
    return fetch_mr_diff.invoke({"service_name": gitlab_name, "mr_id": mr_id})

def _search_code(gitlab_name: str, query: str):
    from src.integrations.gitlab.gitlab import search_service_code
    return search_service_code.invoke({"service_name": gitlab_name, "query": query})
