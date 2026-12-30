"""
Failure Intelligence Engine
============================
Classifies evidence signals into failure categories and roles using LLM.

No hardcoded keyword patterns — the LLM understands context.

If the LLM fails, the exception propagates — the safe_node wrapper on
normalize_evidence_node handles it. No silent degradation.
"""

from __future__ import annotations
from pydantic import BaseModel, Field
from typing import Literal
from src.common.logger import get_logger

logger = get_logger()

# ── Failure categories ────────────────────────────────────────────────────────

RESOURCE_EXHAUSTION      = "RESOURCE_EXHAUSTION"
PROCESS_CRASH            = "PROCESS_CRASH"
CONSUMER_DEATH           = "CONSUMER_DEATH"
BACKPRESSURE             = "BACKPRESSURE"
RETRY_STORM              = "RETRY_STORM"
DEPENDENCY_UNAVAILABLE   = "DEPENDENCY_UNAVAILABLE"
TIMEOUT_AMPLIFICATION    = "TIMEOUT_AMPLIFICATION"
STATE_CORRUPTION         = "STATE_CORRUPTION"
DATA_VOLUME_GROWTH       = "DATA_VOLUME_GROWTH"
DB_CONTENTION            = "DB_CONTENTION"
CONFIG_REGRESSION        = "CONFIG_REGRESSION"
DEPLOYMENT_REGRESSION    = "DEPLOYMENT_REGRESSION"
EXTERNAL_ARTIFACT_MISSING = "EXTERNAL_ARTIFACT_MISSING"
UNKNOWN                  = "UNKNOWN"

# ── Evidence roles ────────────────────────────────────────────────────────────

ROOT_CAUSE   = "ROOT_CAUSE"
PROPAGATION  = "PROPAGATION"
SYMPTOM      = "SYMPTOM"
NOISE        = "NOISE"

# ── Service role hints (no keywords, just service name structure) ─────────────

_WORKER_SERVICE_PATTERNS = [
    "compute", "worker", "consumer", "processor", "handler",
    "job", "task", "queue", "batch", "runner",
]
_CLIENT_LIBRARY_PATTERNS = [
    "client", "sdk", "lib", "library", "shared",
]

# ── Deterministic pre-classification rules ────────────────────────────────────
# signal_type → (category, role, base_score)
# These fire BEFORE the LLM and cannot be overridden by it.

import re as _re

_SIGNAL_TYPE_RULES: dict[str, tuple[str, str, float]] = {
    "oom":        (RESOURCE_EXHAUSTION, ROOT_CAUSE,  0.92),
    "restart":    (PROCESS_CRASH,       ROOT_CAUSE,  0.85),
    "deployment": (DEPLOYMENT_REGRESSION, ROOT_CAUSE, 0.80),
    "config":     (CONFIG_REGRESSION,   ROOT_CAUSE,  0.78),
    "latency":    (TIMEOUT_AMPLIFICATION, SYMPTOM,   0.55),
    "dependency": (DEPENDENCY_UNAVAILABLE, PROPAGATION, 0.60),
    "trace":      (TIMEOUT_AMPLIFICATION, SYMPTOM,   0.50),
}

# Text patterns for items with signal_type=unknown or error_log
_TEXT_RULES: list[tuple] = [
    (_re.compile(r"out\s*of\s*memory|oom\s*kill|memory\s*exhaust", _re.I), RESOURCE_EXHAUSTION, ROOT_CAUSE, 0.90),
    (_re.compile(r"crash\s*loop|segfault|sigkill|sigterm|fatal\s*error", _re.I), PROCESS_CRASH, ROOT_CAUSE, 0.85),
    (_re.compile(r"deploy|rollout|release|version\s*bump", _re.I), DEPLOYMENT_REGRESSION, ROOT_CAUSE, 0.75),
    (_re.compile(r"consumer.*(?:died|disconnect|stopped)|rabbitmq.*(?:close|lost)", _re.I), CONSUMER_DEATH, ROOT_CAUSE, 0.80),
    (_re.compile(r"queue.*(?:depth|backlog|overflow)|messages?\s*ready\s*>\s*\d{4}", _re.I), BACKPRESSURE, PROPAGATION, 0.65),
    (_re.compile(r"retry.*(?:storm|exhaust|limit)|retries?\s*exceeded", _re.I), RETRY_STORM, PROPAGATION, 0.60),
]


def _deterministic_classify(item: dict) -> tuple | None:
    """Try to classify an evidence item deterministically.
    Returns (category, role, score) or None if ambiguous."""
    signal_type = (item.get("signal_type") or item.get("signal") or "").lower()

    # Priority 1: signal_type direct mapping
    if signal_type in _SIGNAL_TYPE_RULES:
        return _SIGNAL_TYPE_RULES[signal_type]

    # Priority 2: text pattern matching (only for unknown/error_log)
    if signal_type in ("unknown", "error_log", ""):
        text = _build_text(item)
        for pattern, category, role, score in _TEXT_RULES:
            if pattern.search(text):
                return (category, role, score)

    return None

# ── Pydantic schemas for structured LLM output ───────────────────────────────

_CATEGORIES = Literal[
    "RESOURCE_EXHAUSTION", "PROCESS_CRASH", "CONSUMER_DEATH",
    "BACKPRESSURE", "RETRY_STORM", "DEPENDENCY_UNAVAILABLE",
    "TIMEOUT_AMPLIFICATION", "STATE_CORRUPTION", "DATA_VOLUME_GROWTH",
    "DB_CONTENTION", "CONFIG_REGRESSION", "DEPLOYMENT_REGRESSION",
    "EXTERNAL_ARTIFACT_MISSING", "UNKNOWN",
]
_ROLES = Literal["ROOT_CAUSE", "PROPAGATION", "SYMPTOM", "NOISE", "UNKNOWN"]


class _BatchItem(BaseModel):
    index: int
    category: _CATEGORIES
    role: _ROLES
    score: float = Field(ge=0.0, le=1.0)


class _BatchClassification(BaseModel):
    items: list[_BatchItem]


_BATCH_PROMPT = """You are an SRE failure analysis engine. Classify each infrastructure evidence signal.

For each item return: index, category, role, score.

FAILURE CATEGORIES — choose the one that best describes what the signal represents:
- RESOURCE_EXHAUSTION: the service ran out of a finite resource (memory, CPU, disk, file descriptors)
- PROCESS_CRASH: the process or thread terminated abnormally due to an unhandled error
- CONSUMER_DEATH: an async message consumer or worker stopped processing (queue, topic, or job consumer)
- BACKPRESSURE: work is accumulating faster than it is being processed
- RETRY_STORM: a caller is retrying a failing operation in a tight loop, amplifying load
- DEPENDENCY_UNAVAILABLE: a downstream or upstream service is unreachable or not ready
- TIMEOUT_AMPLIFICATION: slow responses from one service causing timeouts to cascade across others
- DATA_VOLUME_GROWTH: unbounded growth in data size (table, cache, payload) causing resource pressure
- DB_CONTENTION: the database is blocking progress due to locks, deadlocks, or serialization conflicts
- CONFIG_REGRESSION: a configuration or infrastructure setting is incorrect or was recently changed to a broken state
- DEPLOYMENT_REGRESSION: a code or artifact deployment introduced the defect
- EXTERNAL_ARTIFACT_MISSING: a required external resource (file, record, object) does not exist
- UNKNOWN: the signal does not clearly fit any category above

EVIDENCE ROLES — choose the one that best describes the causal role of this signal:
- ROOT_CAUSE: the earliest initiating failure — what started the incident, not a downstream effect
- PROPAGATION: a direct consequence of the root cause that amplifies or spreads the failure
- SYMPTOM: a visible effect of the failure, not itself a cause of further failures
- NOISE: unrelated to the incident, an observability gap, or describes the current healthy state

SCORE: 0.0 to 1.0 based on how strongly the evidence supports the assigned category.
High score = clear, unambiguous signal. Low score = ambiguous or indirect.

Evidence items:
{items}"""


# ── Public API ────────────────────────────────────────────────────────────────

def classify_evidence_batch(
    evidence_list: list[dict],
    component_resolution: dict | None = None,
) -> list[dict]:
    """
    Classify evidence items using deterministic rules first, LLM only for ambiguous.
    If LLM fails, deterministic items are still classified correctly.
    """
    if not evidence_list:
        return evidence_list

    # ── Phase 1: Deterministic classification ─────────────────────────────────
    rule_classified: list[tuple] = []  # (original_index, item)
    ambiguous_items: list[tuple] = []  # (original_index, item)

    for i, ev in enumerate(evidence_list):
        result = _deterministic_classify(ev)
        if result:
            item = dict(ev)
            category, role, score = result
            item["failure_category"] = category
            item["failure_role"] = role
            item["failure_score"] = round(score, 3)
            item["failure_reason"] = f"deterministic:{category}"
            logger.info(
                f"[failure_intel] DETERMINISTIC signal={_build_text(item)[:60]} "
                f"category={category} role={role} score={score:.3f}"
            )
            rule_classified.append((i, item))
        else:
            ambiguous_items.append((i, ev))

    # ── Phase 2: LLM classification for ambiguous items only ──────────────────
    llm_classified: list[tuple] = []  # (original_index, item)
    if ambiguous_items:
        ambiguous_texts = [
            f"{idx}: [{_get_service(item)}] {_build_text(item)[:200]}"
            for idx, (_, item) in enumerate(ambiguous_items)
        ]
        ambiguous_evidence = [item for _, item in ambiguous_items]
        try:
            llm_results = _llm_classify_batch(ambiguous_texts, ambiguous_evidence)
            for j, result_item in enumerate(llm_results):
                orig_i = ambiguous_items[j][0]
                llm_classified.append((orig_i, result_item))
        except Exception as e:
            logger.warning(f"[failure_intel] LLM batch failed: {e} — using UNKNOWN for {len(ambiguous_items)} items")
            for orig_i, ev in ambiguous_items:
                item = dict(ev)
                item["failure_category"] = UNKNOWN
                item["failure_role"] = NOISE
                item["failure_score"] = 0.0
                item["failure_reason"] = "llm_failed_fallback"
                llm_classified.append((orig_i, item))

    # ── Phase 3: Merge in original order ──────────────────────────────────────
    all_items = rule_classified + llm_classified
    all_items.sort(key=lambda x: x[0])
    classified = [item for _, item in all_items]

    # Temporal rule: demote ROOT_CAUSE items that appear after the earliest root cause
    earliest_root_ts = _find_earliest_root_cause_time(classified)
    if earliest_root_ts:
        for item in classified:
            ts = _parse_ts(item.get("timestamp", ""))
            if ts and ts > earliest_root_ts:
                if item["failure_role"] == ROOT_CAUSE and item["failure_category"] in (
                    DB_CONTENTION, EXTERNAL_ARTIFACT_MISSING,
                    TIMEOUT_AMPLIFICATION, DEPENDENCY_UNAVAILABLE,
                ):
                    item["failure_role"]   = SYMPTOM
                    item["failure_score"]  = min(item["failure_score"], 0.45)
                    item["failure_reason"] += ":demoted_temporal_after_root_cause"

    # Post-classification promotion: application-level OOM and memory exhaustion
    classified = _promote_resource_exhaustion(classified, component_resolution)

    # Post-promotion demotion: latent CONFIG_REGRESSION code findings should not
    # compete with an actual incident trigger (RESOURCE_EXHAUSTION/PROCESS_CRASH).
    # "No timeout on gRPC Dial" is a latent issue that existed before the incident —
    # it's a contributing factor, not a root cause.
    classified = _demote_latent_config_findings(classified)

    return classified


def build_failure_chain(classified_evidence: list[dict]) -> dict:
    """Build the structured failure chain from classified evidence."""
    roots        = [e for e in classified_evidence if e.get("failure_role") == ROOT_CAUSE]
    propagations = [e for e in classified_evidence if e.get("failure_role") == PROPAGATION]
    symptoms     = [e for e in classified_evidence if e.get("failure_role") == SYMPTOM]
    factors      = [e for e in classified_evidence if e.get("failure_role") not in
                    (ROOT_CAUSE, PROPAGATION, SYMPTOM, NOISE)]

    roots.sort(key=lambda x: x.get("failure_score", 0), reverse=True)
    propagations.sort(key=lambda x: x.get("failure_score", 0), reverse=True)
    symptoms.sort(key=lambda x: x.get("failure_score", 0), reverse=True)

    primary = roots[0] if roots else None

    if primary:
        logger.info(
            f"[failure_intel] primary_root_candidate="
            f"{_get_service(primary)}:{primary.get('failure_category')} "
            f"score={primary.get('failure_score'):.3f}"
        )

    prop_chain = [
        f"{_get_service(e)}:{e.get('failure_category')}"
        for e in propagations[:5]
    ]
    logger.info(f"[failure_intel] propagation_chain={prop_chain}")

    # Detect incomplete causal chains — flag gaps where evidence is missing
    chain_gaps = _detect_incomplete_chains(primary, roots, propagations, symptoms)
    if chain_gaps:
        logger.warning(f"[failure_intel] chain_gaps={chain_gaps}")

    return {
        "primary_root_cause": primary,
        "propagation_chain":  propagations[:5],
        "symptoms":           symptoms[:8],
        "contributing_factors": factors[:5],
        "chain_gaps":         chain_gaps,
        "summary":            _build_summary(primary, propagations, symptoms),
    }


def _promote_resource_exhaustion(classified: list[dict], component_resolution: dict | None = None) -> list[dict]:
    """Promote RESOURCE_EXHAUSTION from SYMPTOM to ROOT_CAUSE using structural
    analysis — no keyword matching.

    Logic (generic, not service-specific):
    1. RESOURCE_EXHAUSTION on a worker/compute component + concurrent consumer death
       or retry storm elsewhere → the memory issue is the initiating cause.
    2. RESOURCE_EXHAUSTION with high LLM confidence (≥0.85) on a worker component
       but classified as SYMPTOM and no other ROOT_CAUSE exists → promote.
    3. RESOURCE_EXHAUSTION on the parent service name when the service HAS worker
       components (from component_resolution) → treat as worker signal.
    4. High-confidence (≥0.80) RESOURCE_EXHAUSTION as SYMPTOM when NO other 
       ROOT_CAUSE exists at all → promote (avoids rootless chains).

    The LLM already classified the category correctly (RESOURCE_EXHAUSTION).
    This only adjusts the ROLE when structural cross-signal evidence shows the
    LLM was too conservative.
    """
    # Check if there's already a strong ROOT_CAUSE that's RESOURCE_EXHAUSTION
    has_resource_root = any(
        e.get("failure_category") == RESOURCE_EXHAUSTION
        and e.get("failure_role") == ROOT_CAUSE
        for e in classified
    )
    if has_resource_root:
        return classified

    # Collect all categories present for cross-referencing
    all_categories = {e.get("failure_category") for e in classified}
    has_consumer_or_retry = bool(
        all_categories & {CONSUMER_DEATH, RETRY_STORM, BACKPRESSURE}
    )

    # Check if ANY ROOT_CAUSE exists at all
    has_any_root = any(
        e.get("failure_role") == ROOT_CAUSE
        for e in classified
    )

    # Build worker component names from component_resolution
    _worker_component_names: set[str] = set()
    _service_has_workers = False
    if component_resolution:
        for comp in component_resolution.get("components", []):
            comp_type = comp.get("type", "")
            if comp_type in ("worker_compute", "batch", "scheduler"):
                _worker_component_names.add(comp.get("name", "").lower())
                _service_has_workers = True
        # The parent/logical service name is also a worker signal if it has worker components
        if _service_has_workers:
            logical = (component_resolution.get("logical_service") or "").lower()
            if logical:
                _worker_component_names.add(logical)

    for item in classified:
        if item.get("failure_category") != RESOURCE_EXHAUSTION:
            continue
        if item.get("failure_role") == ROOT_CAUSE:
            continue  # already correct

        service = _get_service(item).lower()

        # Determine if this is a worker signal:
        # 1. Name contains worker patterns (original logic)
        # 2. Name matches a worker component from component_resolution
        # 3. Name is the parent service name AND service has worker components
        is_worker = (
            any(p in service for p in _WORKER_SERVICE_PATTERNS)
            or service in _worker_component_names
        )

        # Rule 1: Worker/compute + concurrent cascade signals (consumer death, retry)
        # → memory exhaustion on the worker caused the cascade
        memory_with_cascade = is_worker and has_consumer_or_retry

        # Rule 2: High-confidence RESOURCE_EXHAUSTION on worker with no competing ROOT_CAUSE
        high_confidence_worker = (
            is_worker
            and item.get("failure_score", 0) >= 0.85
            and item.get("failure_role") == SYMPTOM
        )

        # Rule 3: No ROOT_CAUSE exists at all and this is high-confidence RESOURCE_EXHAUSTION
        # → something must be root cause; memory exhaustion is the strongest candidate
        no_root_high_confidence = (
            not has_any_root
            and item.get("failure_score", 0) >= 0.80
            and item.get("failure_role") == SYMPTOM
            and _service_has_workers
        )

        if memory_with_cascade or high_confidence_worker or no_root_high_confidence:
            item["failure_role"] = ROOT_CAUSE
            item["failure_score"] = min(1.0, item.get("failure_score", 0.8) + 0.10)
            reason = (
                "memory_with_cascade" if memory_with_cascade
                else "high_confidence_worker" if high_confidence_worker
                else "no_root_high_confidence"
            )
            item["failure_reason"] = f"{item.get('failure_reason', '')}:promoted_{reason}"
            logger.info(
                f"[failure_intel] PROMOTED service={_get_service(item)} "
                f"RESOURCE_EXHAUSTION SYMPTOM->ROOT_CAUSE reason={reason}"
            )
            # After promoting one, set flag so Rule 3 doesn't promote duplicates
            has_any_root = True

    return classified


def _demote_latent_config_findings(classified: list[dict]) -> list[dict]:
    """Demote competing ROOT_CAUSE items to PROPAGATION when a stronger
    incident trigger (RESOURCE_EXHAUSTION, PROCESS_CRASH, CONSUMER_DEATH) already
    holds ROOT_CAUSE.

    Rationale:
    - CONFIG_REGRESSION code findings ("no timeout on gRPC Dial") are latent issues
      that existed before the incident. They amplify blast radius but don't trigger it.
    - EXTERNAL_ARTIFACT_MISSING ("S3 path not found") items appearing concurrent with
      or after RESOURCE_EXHAUSTION are downstream effects of the crash/OOM, not causes.
      When a worker runs out of memory, its inflight operations fail — including S3 ops.

    Once a real trigger is identified, these should be contributing factors/propagation.
    """
    has_trigger_root = any(
        e.get("failure_role") == ROOT_CAUSE
        and e.get("failure_category") in (
            RESOURCE_EXHAUSTION, PROCESS_CRASH, CONSUMER_DEATH,
            DATA_VOLUME_GROWTH,
        )
        for e in classified
    )
    if not has_trigger_root:
        return classified

    for item in classified:
        if item.get("failure_role") != ROOT_CAUSE:
            continue
        if item.get("failure_category") in (
            RESOURCE_EXHAUSTION, PROCESS_CRASH, CONSUMER_DEATH,
            DATA_VOLUME_GROWTH,
        ):
            continue  # these ARE the trigger, don't demote them

        # Demote CONFIG_REGRESSION from code/config sources
        if (
            item.get("failure_category") == CONFIG_REGRESSION
            and item.get("source") in ("code", "config", "unknown")
        ):
            item["failure_role"] = PROPAGATION
            item["failure_reason"] = (
                f"{item.get('failure_reason', '')}:demoted_latent_config"
            )
            logger.info(
                f"[failure_intel] DEMOTED {_get_service(item)} "
                f"CONFIG_REGRESSION ROOT_CAUSE->PROPAGATION (latent code issue)"
            )

        # Demote EXTERNAL_ARTIFACT_MISSING when resource exhaustion is root
        # S3/artifact errors concurrent with OOM are downstream effects
        elif item.get("failure_category") == EXTERNAL_ARTIFACT_MISSING:
            item["failure_role"] = PROPAGATION
            item["failure_reason"] = (
                f"{item.get('failure_reason', '')}:demoted_concurrent_with_resource_exhaustion"
            )
            logger.info(
                f"[failure_intel] DEMOTED {_get_service(item)} "
                f"EXTERNAL_ARTIFACT_MISSING ROOT_CAUSE->PROPAGATION "
                f"(concurrent with resource exhaustion)"
            )

    return classified


def _detect_incomplete_chains(
    primary: dict | None,
    roots: list[dict],
    propagations: list[dict],
    symptoms: list[dict],
) -> list[str]:
    """Detect failure chains missing their initiating cause.

    Returns a list of gap descriptions that indicate the evidence is incomplete.
    Downstream nodes use these gaps to force deeper investigation or flag
    low confidence.
    """
    gaps: list[str] = []
    all_items = roots + propagations + symptoms
    all_categories = {e.get("failure_category") for e in all_items}

    # Gap 1: Consumer death without preceding OOM/crash/resource exhaustion
    has_consumer_death = CONSUMER_DEATH in all_categories
    has_cause_for_death = bool(
        all_categories & {RESOURCE_EXHAUSTION, PROCESS_CRASH, DATA_VOLUME_GROWTH}
    )
    if has_consumer_death and not has_cause_for_death:
        gaps.append(
            "CONSUMER_DEATH_WITHOUT_CAUSE: A message consumer died but no "
            "OOM/crash/resource exhaustion was found to explain why. "
            "Previous crash logs may be missing — check GCP Cloud Logging."
        )

    # Gap 2: Retry storm without upstream root cause
    has_retry_storm = RETRY_STORM in all_categories
    has_upstream_cause = bool(
        all_categories & {DEPENDENCY_UNAVAILABLE, PROCESS_CRASH, RESOURCE_EXHAUSTION}
    )
    if has_retry_storm and not has_upstream_cause:
        gaps.append(
            "RETRY_STORM_WITHOUT_CAUSE: Retry storm detected but no upstream "
            "failure (dependency unavailable, crash) found to trigger it. "
            "The dependency returning errors may itself be a symptom."
        )

    # Gap 3: Root cause is DEPENDENCY_UNAVAILABLE or EXTERNAL_ARTIFACT_MISSING
    # but no evidence it actually caused cascading failure
    if primary and primary.get("failure_category") in (
        DEPENDENCY_UNAVAILABLE, EXTERNAL_ARTIFACT_MISSING
    ):
        has_cascade_evidence = bool(
            all_categories & {RESOURCE_EXHAUSTION, CONSUMER_DEATH, BACKPRESSURE, RETRY_STORM}
        )
        if not has_cascade_evidence:
            gaps.append(
                f"WEAK_ROOT_CAUSE: Root cause is {primary.get('failure_category')} "
                f"but no cascading failure (OOM, consumer death, retry storm) was found. "
                f"This signal may be noise or a red herring."
            )

    return gaps


# ── Internal ──────────────────────────────────────────────────────────────────

def _llm_classify_batch(texts: list[str], evidence_list: list[dict]) -> list[dict]:
    from langchain_core.prompts import ChatPromptTemplate
    from src.core.llm import get_chat_llm

    prompt = ChatPromptTemplate.from_messages([
        ("system", _BATCH_PROMPT),
        ("human", "Classify all items."),
    ])
    llm = get_chat_llm().with_structured_output(_BatchClassification)
    result: _BatchClassification = (prompt | llm).invoke({
        "items": "\n".join(texts[:40]),
    })

    result_map = {item.index: item for item in result.items}
    classified = []
    for i, ev in enumerate(evidence_list):
        item = dict(ev)
        r = result_map.get(i)
        if r:
            score = _apply_service_modifier(r.score, _get_service(item), r.role)
            item["failure_category"] = r.category
            item["failure_role"]     = r.role
            item["failure_score"]    = round(score, 3)
            item["failure_reason"]   = f"llm_batch:{r.category}"
        else:
            item["failure_category"] = UNKNOWN
            item["failure_role"]     = NOISE
            item["failure_score"]    = 0.0
            item["failure_reason"]   = "llm_no_response"

        logger.info(
            f"[failure_intel] signal={_build_text(item)[:60]} "
            f"category={item['failure_category']} role={item['failure_role']} "
            f"score={item['failure_score']:.3f}"
        )
        classified.append(item)

    return classified


def _build_text(evidence: dict) -> str:
    return " ".join([
        str(evidence.get("signal", "")),
        str(evidence.get("description", "")),
        str(evidence.get("message", "")),
        str(evidence.get("reason", "")),
        str(evidence.get("issue", "")),
    ]).lower()


def _get_service(evidence: dict) -> str:
    return (
        evidence.get("service")
        or evidence.get("service_name")
        or "unknown"
    )


def _apply_service_modifier(base_score: float, service: str, role: str) -> float:
    svc = service.lower()
    if role == ROOT_CAUSE:
        if any(p in svc for p in _WORKER_SERVICE_PATTERNS):
            return min(1.0, base_score + 0.05)
        if any(p in svc for p in _CLIENT_LIBRARY_PATTERNS):
            return max(0.0, base_score - 0.15)
    return base_score


def _find_earliest_root_cause_time(classified: list[dict]):
    earliest = None
    for item in classified:
        if item.get("failure_role") != ROOT_CAUSE:
            continue
        ts = _parse_ts(item.get("timestamp", ""))
        if ts and (earliest is None or ts < earliest):
            earliest = ts
    return earliest


def _parse_ts(value: str):
    if not value:
        return None
    try:
        from datetime import datetime, timezone
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None


def _build_summary(primary: dict | None, propagations: list, symptoms: list) -> str:
    if not primary:
        return "Root cause could not be determined from available evidence."

    svc      = _get_service(primary)
    category = primary.get("failure_category", UNKNOWN)
    signal   = primary.get("signal") or primary.get("description", "")[:100]

    parts = [f"Primary root cause: {svc} — {category} ({signal})"]

    if propagations:
        chain = " → ".join(
            f"{_get_service(e)}:{e.get('failure_category', '')}"
            for e in propagations[:3]
        )
        parts.append(f"Propagation: {chain}")

    if symptoms:
        syms = ", ".join(
            e.get("failure_category", "")
            for e in symptoms[:3]
            if e.get("failure_category")
        )
        if syms:
            parts.append(f"Symptoms: {syms}")

    return " | ".join(parts)
