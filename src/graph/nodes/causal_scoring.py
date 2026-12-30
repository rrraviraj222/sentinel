from collections import defaultdict
from datetime import datetime
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.graph.intelligence.probabilistic_scoring import calculate_probabilistic_scores
from src.state.incident_state import IncidentState

logger = get_logger()

# ── Global signal weights (universal, not service-specific) ───────────────────
# These are the base importance of each failure category regardless of service.
# Service criticality multipliers are applied ON TOP of these.

_GLOBAL_SIGNAL_WEIGHTS: dict[str, float] = {
    # ROOT CAUSE categories — highest global weight
    "RESOURCE_EXHAUSTION":      0.92,
    "PROCESS_CRASH":            0.88,
    "DATA_VOLUME_GROWTH":       0.85,
    "CONFIG_REGRESSION":        0.82,
    "DEPLOYMENT_REGRESSION":    0.82,
    # PROPAGATION categories — medium global weight
    "CONSUMER_DEATH":           0.75,
    "BACKPRESSURE":             0.68,
    "RETRY_STORM":              0.65,
    "DEPENDENCY_UNAVAILABLE":   0.60,
    "TIMEOUT_AMPLIFICATION":    0.55,
    # SYMPTOM categories — lower global weight
    "DB_CONTENTION":            0.40,
    "EXTERNAL_ARTIFACT_MISSING": 0.35,
    "STATE_CORRUPTION":         0.35,
    # Default for unclassified
    "UNKNOWN":                  0.20,
}

# ── Role multipliers ──────────────────────────────────────────────────────────
_ROLE_MULTIPLIERS: dict[str, float] = {
    "ROOT_CAUSE":  1.5,
    "PROPAGATION": 1.0,
    "SYMPTOM":     0.5,
    "NOISE":       0.1,
}

# ── Deterministic role overrides ──────────────────────────────────────────────
# Breaks circular LLM dependency: if signal_type/category is unambiguous,
# override the LLM-assigned failure_role for scoring purposes.
# This prevents: LLM wrongly marks symptom as ROOT_CAUSE → gets 1.5x boost
# → floats to top → RCA treats it as gospel.

# Categories that are ALWAYS root causes (resource state changes)
_DETERMINISTIC_ROOT_CATEGORIES: set[str] = {
    "RESOURCE_EXHAUSTION", "PROCESS_CRASH", "DEPLOYMENT_REGRESSION",
    "CONFIG_REGRESSION", "DATA_VOLUME_GROWTH",
}

# Categories that are ALWAYS symptoms/propagation (downstream effects)
_DETERMINISTIC_SYMPTOM_CATEGORIES: set[str] = {
    "TIMEOUT_AMPLIFICATION", "DB_CONTENTION",
}

# signal_type → forced role (from upstream agent classification)
_SIGNAL_TYPE_ROLE_OVERRIDE: dict[str, str] = {
    "oom":        "ROOT_CAUSE",
    "restart":    "ROOT_CAUSE",
    "deployment": "ROOT_CAUSE",
    "config":     "ROOT_CAUSE",
    "latency":    "SYMPTOM",
}


def _resolve_role(item: dict) -> str:
    """
    Determine the scoring role using deterministic signals first,
    falling back to LLM-assigned failure_role only for ambiguous items.
    """
    signal_type = (item.get("signal_type") or item.get("signal") or "").lower()
    failure_cat = item.get("failure_category", "")
    llm_role = item.get("failure_role", "")

    # Priority 1: signal_type override (agent already classified this)
    if signal_type in _SIGNAL_TYPE_ROLE_OVERRIDE:
        return _SIGNAL_TYPE_ROLE_OVERRIDE[signal_type]

    # Priority 2: category-based override (unambiguous failure modes)
    if failure_cat in _DETERMINISTIC_ROOT_CATEGORIES:
        return "ROOT_CAUSE"
    if failure_cat in _DETERMINISTIC_SYMPTOM_CATEGORIES:
        return "SYMPTOM"

    # Priority 3: LLM-assigned role (for genuinely ambiguous signals)
    return llm_role

# ── Temporal multipliers ──────────────────────────────────────────────────────
_TEMPORAL_EARLIEST  = 1.5   # earliest strong signal in the window
_TEMPORAL_DURING    = 1.0   # during incident window
_TEMPORAL_LATE      = 0.7   # after many symptoms already appeared


def _parse_time(value):
    if not value:
        return None
    try:
        if isinstance(value, datetime):
            return value
        text = str(value).strip()
        text = text.replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    except Exception:
        return None


def _item_time(item):
    return (
        _parse_time(item.get("timestamp"))
        or _parse_time(item.get("time"))
        or _parse_time(item.get("first_seen"))
        or _parse_time(item.get("observed_at"))
        or _parse_time(item.get("created_at"))
    )


def _item_service(item):
    return (
        item.get("service")
        or item.get("service_name")
        or item.get("target_service")
        or item.get("source_service")
        or "unknown"
    )


@safe_node("causal_scoring", fallback={"causal_evidence": []})
def causal_scoring_node(state: IncidentState) -> dict:
    logger.info("Running causal scoring")

    evidence = [e for e in (state.get("normalized_evidence", []) or []) if isinstance(e, dict)]
    traces = state.get("trace_findings", {}) or {}
    dependency_edges = [e for e in (state.get("causal_graph_edges", []) or []) if isinstance(e, dict)]

    # Apply fallback service to any evidence missing a service field
    fallback_service = (
        state.get("canonical_service_name")
        or (state.get("parsed_input") or {}).get("service_name")
        or ""
    )
    if fallback_service:
        for item in evidence:
            if not item.get("service") or item.get("service") == "unknown":
                item["service"] = fallback_service

    # ── Temporal deception guard ─────────────────────────────────────────────
    # If the "earliest" signal is DEPENDENCY_UNAVAILABLE or EXTERNAL_ARTIFACT_MISSING
    # but there's no evidence it caused cascading failure, don't give it temporal boost.
    # This prevents red herrings (e.g. gRPC NotFound that was always there) from
    # being boosted just because they appeared first in the timeline.
    failure_chain = state.get("failure_chain") or {}
    if not isinstance(failure_chain, dict):
        failure_chain = {}
    chain_gaps = failure_chain.get("chain_gaps") or []
    has_weak_root_gap = any("WEAK_ROOT_CAUSE" in g for g in chain_gaps)
    has_consumer_death_gap = any("CONSUMER_DEATH_WITHOUT_CAUSE" in g for g in chain_gaps)

    # ── Worker-component memory promotion ─────────────────────────────────────
    # When RESOURCE_EXHAUSTION has role=ROOT_CAUSE on a worker/compute component
    # AND the investigation also has DEPENDENCY_UNAVAILABLE/RETRY_STORM/EXTERNAL_ARTIFACT_MISSING,
    # the memory issue is more fundamental (upstream cause) while dependencies being
    # unavailable is a downstream effect of the process dying. Boost memory, demote deps.
    _has_resource_root = any(
        e.get("failure_category") == "RESOURCE_EXHAUSTION"
        and e.get("failure_role") == "ROOT_CAUSE"
        for e in evidence
    )
    _has_high_resource_symptom = any(
        e.get("failure_category") == "RESOURCE_EXHAUSTION"
        and e.get("failure_role") == "SYMPTOM"
        and float(e.get("failure_score", 0) or 0) >= 0.80
        for e in evidence
    )
    # Check component_resolution for worker types
    _component_resolution = state.get("component_resolution") or {}
    if not isinstance(_component_resolution, dict):
        _component_resolution = {}
    _has_worker_components = any(
        c.get("type", "") in ("worker_compute", "batch", "scheduler")
        for c in _component_resolution.get("components", [])
        if isinstance(c, dict)
    )
    _has_dep_noise = any(
        e.get("failure_category") in ("DEPENDENCY_UNAVAILABLE", "EXTERNAL_ARTIFACT_MISSING", "RETRY_STORM")
        and e.get("failure_role") in ("ROOT_CAUSE", "PROPAGATION")
        for e in evidence
    )
    # Activate resource_over_deps when:
    # 1. RESOURCE_EXHAUSTION is ROOT_CAUSE + dep signals exist, OR
    # 2. High-scoring RESOURCE_EXHAUSTION SYMPTOM on worker service + dep signals dominating
    _resource_over_deps = (
        (_has_resource_root and _has_dep_noise)
        or (_has_high_resource_symptom and _has_worker_components and _has_dep_noise)
    )

    scored = []

    # Dependency lookup: service -> downstream services
    dependency_lookup = defaultdict(set)
    dependency_confidence = {}

    for edge in dependency_edges:
        src = edge.get("source")
        dst = edge.get("target")
        if src and dst:
            dependency_lookup[src].add(dst)
            key = (src, dst)
            confidence = float(edge.get("confidence", 0.0) or 0.0)
            dependency_confidence[key] = max(
                dependency_confidence.get(key, 0.0),
                confidence,
            )

    # Runtime trace service lookup
    runtime_services = set()
    spans = [s for s in (traces.get("spans", []) or []) if isinstance(s, dict)]
    for span in spans:
        svc = (
            span.get("service")
            or span.get("service_name")
            or span.get("target")
        )
        if svc:
            runtime_services.add(svc)

    # Build earliest event time by service
    earliest_by_service = {}
    for item in evidence:
        svc = _item_service(item)
        ts = _item_time(item)
        if not svc or svc == "unknown" or not ts:
            continue
        if svc not in earliest_by_service or ts < earliest_by_service[svc]:
            earliest_by_service[svc] = ts

    # Find the global earliest ROOT_CAUSE timestamp for temporal scoring
    earliest_root_ts = None
    for item in evidence:
        if item.get("failure_role") == "ROOT_CAUSE":
            ts = _item_time(item)
            if ts and (earliest_root_ts is None or ts < earliest_root_ts):
                earliest_root_ts = ts

    # Count total symptom signals to detect "late in cascade" position
    symptom_count = sum(1 for i in evidence if i.get("failure_role") == "SYMPTOM")

    # Score evidence
    for item in evidence:
        item = dict(item)
        service = _item_service(item)
        failure_role = item.get("failure_role", "")
        failure_cat  = item.get("failure_category", "UNKNOWN")
        item_ts      = _item_time(item)

        # ── 1. Global signal weight ──────────────────────────────────────────────────
        # Use engine failure_score if available (already incorporates pattern match score)
        # Fall back to global weight table, then legacy base score
        engine_score  = float(item.get("failure_score", 0.0) or 0.0)
        global_weight = _GLOBAL_SIGNAL_WEIGHTS.get(failure_cat, float(item.get("score", 0.3)))
        # Take the higher of engine score and global weight as the base
        base_global = max(engine_score, global_weight) if engine_score > 0 else global_weight

        # ── 2. Service criticality multiplier ──────────────────────────────────────────
        # Use repo-derived profile if available, fall back to item-level multiplier
        if failure_cat:
            try:
                from src.graph.intelligence.service_profile_builder import get_criticality_multiplier
                profile = (
                    (state.get("service_profiles") or {}).get(service)
                    if isinstance(state.get("service_profiles"), dict) else None
                ) or (
                    state.get("service_criticality_profile")
                    if isinstance(state.get("service_criticality_profile"), dict) else None
                )
                if profile:
                    criticality_mult, crit_reason = get_criticality_multiplier(profile, failure_cat)
                    item["criticality_multiplier"] = criticality_mult
                    item["criticality_reason"] = crit_reason
                else:
                    criticality_mult = float(item.get("criticality_multiplier", 1.0) or 1.0)
            except Exception:
                criticality_mult = float(item.get("criticality_multiplier", 1.0) or 1.0)
        else:
            criticality_mult = float(item.get("criticality_multiplier", 1.0) or 1.0)

        # ── 3. Failure role multiplier (deterministic override) ─────────────────────
        resolved_role = _resolve_role(item)
        role_mult = _ROLE_MULTIPLIERS.get(resolved_role, 1.0)

        # ── 4. Temporal multiplier ────────────────────────────────────────────────────────
        temporal_mult = _TEMPORAL_DURING
        if item_ts and earliest_root_ts:
            if item_ts <= earliest_root_ts:
                temporal_mult = _TEMPORAL_EARLIEST   # at or before root cause
            elif symptom_count >= 3:
                temporal_mult = _TEMPORAL_LATE        # late in a long symptom chain
        elif item_ts is None:
            temporal_mult = _TEMPORAL_DURING          # no timestamp — neutral

        # Temporal deception guard: if chain_gaps flagged WEAK_ROOT_CAUSE and
        # this item is the "earliest" DEPENDENCY_UNAVAILABLE/EXTERNAL_ARTIFACT_MISSING,
        # don't give it the earliest boost — it may be a red herring.
        if (
            has_weak_root_gap
            and temporal_mult == _TEMPORAL_EARLIEST
            and failure_cat in ("DEPENDENCY_UNAVAILABLE", "EXTERNAL_ARTIFACT_MISSING")
        ):
            temporal_mult = _TEMPORAL_DURING
            reasons_note = "temporal_demoted:weak_root_no_cascade"
        # If consumer death gap exists, boost RESOURCE_EXHAUSTION items that
        # are at the earliest position — they are likely the true root cause.
        elif (
            has_consumer_death_gap
            and failure_cat == "RESOURCE_EXHAUSTION"
            and temporal_mult >= _TEMPORAL_DURING
        ):
            temporal_mult = _TEMPORAL_EARLIEST
            reasons_note = "temporal_boosted:consumer_death_needs_cause"
        # Worker-component memory promotion: when RESOURCE_EXHAUSTION is ROOT_CAUSE
        # and there are also DEPENDENCY_UNAVAILABLE/RETRY_STORM signals, the deps
        # are downstream effects. Demote deps, boost resource exhaustion.
        elif (
            _resource_over_deps
            and failure_cat in ("DEPENDENCY_UNAVAILABLE", "EXTERNAL_ARTIFACT_MISSING", "RETRY_STORM")
            and failure_role in ("ROOT_CAUSE", "PROPAGATION")
            and temporal_mult == _TEMPORAL_EARLIEST
        ):
            temporal_mult = _TEMPORAL_DURING
            reasons_note = "temporal_demoted:resource_exhaustion_is_root"
        elif (
            _resource_over_deps
            and failure_cat == "RESOURCE_EXHAUSTION"
            and failure_role in ("ROOT_CAUSE", "SYMPTOM")
        ):
            temporal_mult = _TEMPORAL_EARLIEST
            reasons_note = "temporal_boosted:resource_over_deps"
        else:
            reasons_note = ""

        # ── 5. Evidence confidence ────────────────────────────────────────────────────────
        raw_conf = item.get("confidence", "")
        if isinstance(raw_conf, str):
            conf = {"high": 1.0, "medium": 0.7, "low": 0.4}.get(raw_conf.lower(), 0.8)
        elif isinstance(raw_conf, (int, float)):
            conf = float(raw_conf)
        else:
            conf = 0.8  # default when not specified

        # ── 6. Dependency graph additive boost (kept from original) ──────────────────
        dep_boost = 0.0
        dep_reasons = []
        downstreams = dependency_lookup.get(service, set())
        if downstreams:
            dep_boost += 0.10
            dep_reasons.append("known_dependency_service")
        best_dep_conf = max(
            (dependency_confidence.get((service, d), 0.0) for d in downstreams),
            default=0.0,
        )
        if best_dep_conf >= 0.8:
            dep_boost += 0.15
            dep_reasons.append("high_confidence_dependency")
        elif best_dep_conf >= 0.5:
            dep_boost += 0.08
            dep_reasons.append("medium_confidence_dependency")

        # Temporal upstream-before-downstream boost
        service_time = earliest_by_service.get(service)
        if service_time and downstreams:
            for downstream in downstreams:
                downstream_time = earliest_by_service.get(downstream)
                if downstream_time and service_time < downstream_time:
                    dep_boost += 0.15
                    dep_reasons.append("temporal_upstream_before_downstream")
                    break

        # ── 7. Final score formula ────────────────────────────────────────────────────────
        # final = global_weight * criticality_mult * role_mult * temporal_mult * confidence
        #       + dep_boost (additive, kept from original for graph-aware scoring)
        multiplicative = base_global * criticality_mult * role_mult * temporal_mult * conf
        final_score = min(1.0, round(multiplicative + dep_boost, 3))

        reasons = [
            f"global_weight={base_global:.3f}",
            f"criticality_mult={criticality_mult}({item.get('criticality_reason', 'no_profile')})",
            f"role_mult={role_mult}({resolved_role}" + (f",llm_said={failure_role}" if resolved_role != failure_role else "") + ")",
            f"temporal_mult={temporal_mult}",
            f"confidence={conf:.2f}",
        ]
        if reasons_note:
            reasons.append(reasons_note)
        if dep_reasons:
            reasons.extend(dep_reasons)
        if failure_cat:
            reasons.append(f"category:{failure_cat}")

        logger.info(
            f"[criticality_score] signal={failure_cat} "
            f"global={base_global:.3f} service_multiplier={criticality_mult} "
            f"role={role_mult} temporal={temporal_mult} final={final_score:.3f}"
        )

        item["causal_score"] = final_score
        item["score_breakdown"] = {
            "global_weight":       round(base_global, 3),
            "criticality_mult":    criticality_mult,
            "role_mult":           role_mult,
            "temporal_mult":       temporal_mult,
            "confidence":          round(conf, 3),
            "dep_boost":           round(dep_boost, 3),
            "final_score":         final_score,
            "reasons":             reasons,
        }
        scored.append(item)

    scored.sort(
        key=lambda x: x.get("causal_score", 0.0),
        reverse=True,
    )

    for item in scored[:10]:
        logger.info(
            f"[causal_top] {_item_service(item)} | "
            f"{item.get('signal') or item.get('reason') or 'unknown'} | "
            f"score={item.get('causal_score')} | "
            f"reasons={item.get('score_breakdown', {}).get('reasons', [])}"
        )

    # ──────────────────────────────────────────────────────────
    # Probabilistic scoring (weighted multi-dimensional)
    # Pass the scored list directly to avoid state read-before-write issue
    # ──────────────────────────────────────────────────────────

    state_with_scored = {**state, "causal_evidence": scored}
    prob_result = calculate_probabilistic_scores(state_with_scored)

    logger.info(
        f"Causal scoring: {len(scored)} heuristic, "
        f"root_cause={prob_result['root_cause_confidence'].get('service', 'unknown')} "
        f"(confidence={prob_result['root_cause_confidence'].get('label', 'none')}), "
        f"uncertainty={prob_result['uncertainty_score']}"
    )

    return {
        "causal_evidence": scored,
        "probabilistic_scores": prob_result["probabilistic_scores"],
        "root_cause_confidence": prob_result["root_cause_confidence"],
        "uncertainty_score": prob_result["uncertainty_score"],
        "propagation_scores": prob_result["propagation_scores"],
    }
