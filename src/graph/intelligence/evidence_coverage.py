"""
Evidence Coverage Validator
============================
Before final RCA, validates that:
- All service aliases were queried (not just gcp_names[0])
- OOM/crash/consumer death was searched before accepting DB/S3 as root cause
- No source failed silently (429, timeout, empty)
- Compute/worker containers were included

Outputs coverage_score, missing_sources, warnings.
Low coverage → lower RCA confidence + explain gaps.
"""

from __future__ import annotations

from src.common.logger import get_logger
from src.graph.intelligence.evidence_planner import EvidenceRequest, _SOURCE_MATRIX

logger = get_logger()

# ── Fatal signal categories that MUST be searched before accepting symptoms ───
_FATAL_NEEDS = {"oom_or_memory_failure", "async_consumer_failure", "process_crash"}

# ── Symptom categories that should NOT be root cause without fatal search ─────
_SYMPTOM_CATEGORIES = {"DB_CONTENTION", "EXTERNAL_ARTIFACT_MISSING", "TIMEOUT_AMPLIFICATION"}


def validate_evidence_coverage(
    evidence_plan: list[EvidenceRequest],
    executed_queries: list[dict],
    state: dict,
) -> dict:
    """
    Validate coverage of the evidence collection phase.

    Args:
        evidence_plan: list of EvidenceRequest from evidence_planner
        executed_queries: list of {source, alias, result_count, status, error}
        state: full investigation state

    Returns:
        {
            "coverage_score": float,
            "missing_sources": list[str],
            "queried_aliases": list[str],
            "warnings": list[str],
            "fatal_needs_covered": bool,
            "alias_coverage_ratio": float,
        }
    """
    warnings: list[str] = []
    missing_sources: list[str] = []

    # ── 1. Alias coverage ─────────────────────────────────────────────────────
    planned_aliases: set[str] = set()
    for req in evidence_plan:
        planned_aliases.update(req.aliases)

    queried_aliases: set[str] = {
        q.get("alias") or q.get("component", "")
        for q in executed_queries
        if q.get("alias") or q.get("component")
    }

    # Also pick up components recorded directly in raw_gcp_evidence by gcp_node.
    # Prefer the evidence passed in state["raw_gcp_evidence"] which is current-run evidence.
    raw_gcp = state.get("raw_gcp_evidence") or {}
    for alias in raw_gcp.get("queried_aliases", []) + raw_gcp.get("queried_components", []):
        if alias:
            queried_aliases.add(alias)

    # Restrict planned_aliases to only real registry components.
    # Generated suffix variants (e.g. inventory-api-compute) that don't exist as
    # actual deployments must not count as "unqueried".
    real_components = _get_registry_components(state)
    if real_components:
        planned_aliases = {a for a in planned_aliases if a in real_components or a in queried_aliases}
    if not planned_aliases:
        planned_aliases = queried_aliases  # nothing to compare against

    # An alias is considered "covered" if it was queried regardless of result count.
    # Zero results means no logs exist — not that the alias was skipped.
    unqueried = planned_aliases - queried_aliases

    # If queried_aliases already covers all planned ones, alias_coverage = 1.0
    # even if GCP returned 0 entries (which is a data gap, not a query gap).
    alias_coverage = (
        1.0 if not planned_aliases
        else len(queried_aliases & planned_aliases) / len(planned_aliases)
    )

    if len(queried_aliases) == 1 and len(planned_aliases) > 1:
        warnings.append(
            f"[evidence_coverage] warning=queried_only_first_alias "
            f"queried={list(queried_aliases)} planned={list(planned_aliases)[:5]}"
        )
    elif unqueried:
        warnings.append(
            f"[evidence_coverage] unqueried_aliases={list(unqueried)[:5]}"
        )

    # ── 2. Fatal needs coverage ───────────────────────────────────────────────
    planned_needs = {req.need for req in evidence_plan}
    fatal_covered = bool(_FATAL_NEEDS & planned_needs)

    if not fatal_covered:
        warnings.append(
            "[evidence_coverage] fatal_needs_not_planned: "
            "OOM/crash/consumer death was not searched — "
            "DB/S3 symptoms may be incorrectly ranked as root cause"
        )
        missing_sources.append("oom_or_memory_failure")
        missing_sources.append("async_consumer_failure")

    # ── 3. Source execution failures ─────────────────────────────────────────
    failed_sources: list[str] = []
    empty_sources: list[str] = []

    for q in executed_queries:
        status = q.get("status", "")
        source = q.get("source", "")
        alias = q.get("alias", "")
        count = q.get("result_count", 0)

        if status in ("error", "429", "timeout"):
            failed_sources.append(f"{source}:{alias}")
        elif count == 0:
            empty_sources.append(f"{source}:{alias}")

    if failed_sources:
        warnings.append(f"[evidence_coverage] failed_sources={failed_sources}")
        missing_sources.extend(failed_sources)

    # ── 4. Compute/worker alias check ─────────────────────────────────────────
    compute_aliases = [a for a in queried_aliases
                       if any(s in a for s in ["compute", "worker", "consumer", "processor"])]
    # Only warn if the service actually has worker/compute components in the registry
    has_worker_components = any(
        any(s in c for s in ["compute", "worker", "consumer", "processor"])
        for c in (real_components or [])
    )
    if not compute_aliases and has_worker_components:
        warnings.append(
            "[evidence_coverage] warning=no_compute_worker_alias_queried — "
            "OOM/consumer failures in worker containers may be missed"
        )

    # ── 5. Symptom-as-root-cause check ───────────────────────────────────────
    failure_chain = state.get("failure_chain") or {}
    primary = failure_chain.get("primary_root_cause") or {}
    primary_category = primary.get("failure_category", "")

    if primary_category in _SYMPTOM_CATEGORIES and not fatal_covered:
        warnings.append(
            f"[evidence_coverage] symptom_ranked_as_root_cause: "
            f"category={primary_category} — "
            f"OOM/crash/consumer death evidence was not observed, "
            f"not confirmed absent. Re-query with broader aliases."
        )

    # ── 6. GCP logs result count from state ──────────────────────────────────
    raw_gcp = state.get("raw_gcp_evidence") or {}
    error_logs = raw_gcp.get("error_logs", "")
    if isinstance(error_logs, str) and (
        "No log entries found" in error_logs or "No error logs found" in error_logs
    ):
        warnings.append(
            "[evidence_coverage] warning=gcp_logs_returned_empty — "
            "check if severity filter (ERROR) is too strict; "
            "OOM may log at WARNING level"
        )
        missing_sources.append("gcp_logs:warning_severity")

    # ── 7. Score ──────────────────────────────────────────────────────────────
    score = _compute_coverage_score(
        alias_coverage=alias_coverage,
        fatal_covered=fatal_covered,
        failed_count=len(failed_sources),
        has_compute_alias=bool(compute_aliases),
        empty_ratio=len(empty_sources) / max(len(executed_queries), 1),
    )

    for w in warnings:
        logger.warning(w)

    logger.info(
        f"[evidence_coverage] score={score:.3f} "
        f"alias_coverage={alias_coverage:.2f} "
        f"fatal_covered={fatal_covered} "
        f"missing={missing_sources}"
    )

    return {
        "coverage_score": round(score, 3),
        "missing_sources": missing_sources,
        "queried_aliases": sorted(queried_aliases),
        "unqueried_aliases": sorted(unqueried),
        "warnings": warnings,
        "fatal_needs_covered": fatal_covered,
        "alias_coverage_ratio": round(alias_coverage, 3),
        "failed_sources": failed_sources,
        "empty_sources": empty_sources[:10],
    }


def _compute_coverage_score(
    alias_coverage: float,
    fatal_covered: bool,
    failed_count: int,
    has_compute_alias: bool,
    empty_ratio: float,
) -> float:
    score = 0.0
    score += alias_coverage * 0.35          # 35% — did we query all aliases?
    score += (1.0 if fatal_covered else 0.0) * 0.35   # 35% — did we check OOM/crash?
    score += (1.0 if has_compute_alias else 0.0) * 0.15  # 15% — compute/worker included?
    score -= failed_count * 0.05            # -5% per failed source
    score -= empty_ratio * 0.10             # -10% if many sources returned empty
    return max(0.0, min(1.0, score))


def apply_coverage_to_confidence(
    weighted_confidence: float,
    coverage: dict,
) -> tuple[float, str]:
    """
    Lower RCA confidence when coverage is insufficient.
    Returns (adjusted_confidence, explanation).
    """
    score = coverage.get("coverage_score", 1.0)
    warnings = coverage.get("warnings", [])

    if score >= 0.8:
        return weighted_confidence, ""

    # Scale down confidence proportionally to coverage gap
    gap = 1.0 - score
    adjusted = round(weighted_confidence * (1.0 - gap * 0.4), 4)

    explanation_parts = []
    if not coverage.get("fatal_needs_covered"):
        explanation_parts.append(
            "OOM/crash/consumer death evidence was not observed — "
            "DB/S3 errors may be symptoms, not root cause"
        )
    if coverage.get("unqueried_aliases"):
        explanation_parts.append(
            f"Aliases not queried: {coverage['unqueried_aliases'][:3]}"
        )
    if coverage.get("failed_sources"):
        explanation_parts.append(
            f"Sources failed: {coverage['failed_sources'][:3]}"
        )

    explanation = "; ".join(explanation_parts)

    logger.info(
        f"[evidence_coverage] confidence_adjusted "
        f"original={weighted_confidence:.3f} adjusted={adjusted:.3f} "
        f"coverage_score={score:.3f}"
    )

    return adjusted, explanation


def build_coverage_gap_message(coverage: dict) -> str:
    """
    Build a human-readable message explaining what evidence was missing.
    Used in RCA report when coverage is low.
    """
    if coverage.get("coverage_score", 1.0) >= 0.8:
        return ""

    lines = ["**Evidence Coverage Gaps:**\n"]

    if not coverage.get("fatal_needs_covered"):
        lines.append(
            "- OOM, process crash, and consumer death signals were not confirmed absent — "
            "they may exist in unqueried container aliases"
        )

    unqueried = coverage.get("unqueried_aliases", [])
    if unqueried:
        lines.append(f"- Aliases not queried: `{'`, `'.join(unqueried[:5])}`")

    failed = coverage.get("failed_sources", [])
    if failed:
        lines.append(f"- Sources that failed or timed out: `{'`, `'.join(failed[:5])}`")

    for w in coverage.get("warnings", []):
        if "gcp_logs_returned_empty" in w:
            lines.append(
                "- GCP log query returned 0 results — "
                "severity filter may be too strict (OOM often logs at WARNING)"
            )
        if "no_compute_worker_alias" in w:
            lines.append(
                "- No compute/worker container aliases were queried — "
                "worker-side failures may be invisible"
            )

    return "\n".join(lines)


def _get_registry_components(state: dict) -> set[str]:
    """
    Return the set of real deployment/component names for the investigated service
    from the registry. Used to filter out generated alias variants that don't exist.
    Returns empty set if registry is unavailable.
    """
    try:
        parsed = state.get("parsed_input") or {}
        service = (
            state.get("canonical_service_name")
            or parsed.get("service_name")
            or ""
        )
        namespace = (
            state.get("resolved_namespace")
            or state.get("active_namespace")
            or parsed.get("namespace")
            or ""
        )
        if not service or not namespace:
            return set()

        from src.pipeline.service_registry import resolve
        row = resolve(service, namespace)
        if not row:
            return set()

        components: set[str] = {service}
        for comp_name in (row.get("components") or {}).keys():
            components.add(comp_name)
        # Also add k8s_and_prometheus name
        k8s = row.get("k8s_and_prometheus")
        if k8s:
            components.add(k8s)
        return components
    except Exception:
        return set()
