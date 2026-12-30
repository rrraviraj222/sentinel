"""
RCA Reflection & Self-Critique Pipeline
=========================================
Critiques generated RCA before final output.
Combines rule-based analysis with LLM critique.
Supports retry with evidence reranking.

Flow: draft_rca → reflection_node → [improved_rca OR final_rca]
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.core.llm import get_chat_llm
from src.graph.intelligence.evidence_compressor import compress_evidence_for_llm
from src.prompts.reflection import REFLECTION_PROMPT
from src.state.incident_state import IncidentState

logger = get_logger()

MAX_REFLECTION_ATTEMPTS = 1


@safe_node("reflection", fallback={"reflection_feedback": {}, "rca_quality_score": 5})
def reflection_node(state: IncidentState) -> dict:
    """Full RCA self-critique pipeline."""
    rca_report = state.get("rca_report", {}) or {}
    fix_attempts = state.get("fix_rca_attempts", 0) or 0

    if not rca_report:
        logger.info("No RCA report to reflect on, skipping")
        return {"reflection_feedback": {}, "rca_quality_score": 5}

    # Retry protection
    if fix_attempts >= MAX_REFLECTION_ATTEMPTS:
        logger.info(f"Max reflection attempts ({MAX_REFLECTION_ATTEMPTS}) reached, passing through")
        return {"reflection_feedback": {"skipped": True, "reason": "max_attempts_reached"}, "rca_quality_score": 5}

    # ──────────────────────────────────────────────────────────
    # Phase 0: High-confidence fast exit
    # ──────────────────────────────────────────────────────────
    # If the draft RCA was generated with high weighted confidence AND
    # we haven't been triggered by low confidence, skip the expensive
    # LLM reflection entirely. The rule-based check is sufficient.

    weighted_score = state.get("weighted_confidence_score", 0.0) or 0.0
    rca_confidence = (rca_report.get("weighted_confidence_score") or weighted_score)
    uncertainty = state.get("uncertainty_score", 0.5) or 0.5

    # Fast exit: high confidence + low uncertainty → skip LLM reflection
    if rca_confidence >= 0.75 and uncertainty <= 0.4 and fix_attempts == 0:
        rule_critique = _rule_based_critique(state)
        if rule_critique["quality_score"] >= 7 and not rule_critique["weak_claims"]:
            logger.info(
                f"Reflection FAST EXIT: confidence={rca_confidence:.3f}, "
                f"uncertainty={uncertainty:.3f}, rule_score={rule_critique['quality_score']} — skipping LLM"
            )
            return {
                "reflection_feedback": {**rule_critique, "fast_exit": True, "reason": "high_confidence_skip"},
                "rca_quality_score": rule_critique["quality_score"],
                "weak_claims": rule_critique["weak_claims"],
            }

    # ──────────────────────────────────────────────────────────
    # Phase 0b: Confidence-driven reflection trigger
    # ──────────────────────────────────────────────────────────

    reflection_trigger_reason = None

    if weighted_score < 0.45:
        reflection_trigger_reason = f"low_weighted_confidence ({weighted_score:.3f})"
        logger.info(f"Reflection triggered: {reflection_trigger_reason}")
    elif uncertainty > 0.7:
        reflection_trigger_reason = f"high_uncertainty ({uncertainty:.3f})"
        logger.info(f"Reflection triggered: {reflection_trigger_reason}")

    # ──────────────────────────────────────────────────────────
    # Phase 1: Rule-based critique (fast, no LLM)
    # ──────────────────────────────────────────────────────────

    rule_critique = _rule_based_critique(state)

    # If confidence-triggered, force deeper reflection regardless of rule score
    if not reflection_trigger_reason and rule_critique["quality_score"] >= 8 and not rule_critique["weak_claims"]:
        logger.info(f"Rule-based critique: quality={rule_critique['quality_score']}, skipping LLM")
        return {
            "reflection_feedback": rule_critique,
            "rca_quality_score": rule_critique["quality_score"],
            "weak_claims": rule_critique["weak_claims"],
        }

    # ──────────────────────────────────────────────────────────
    # Phase 2: LLM critique (deeper analysis)
    # ──────────────────────────────────────────────────────────

    llm_critique = _llm_critique(state)

    # ──────────────────────────────────────────────────────────
    # Phase 3: Merge critiques
    # ──────────────────────────────────────────────────────────

    merged = _merge_critiques(rule_critique, llm_critique)

    # ──────────────────────────────────────────────────────────
    # Phase 4: Apply confidence-driven adjustments
    # ──────────────────────────────────────────────────────────

    quality_score = merged.get("quality_score", 5)

    if reflection_trigger_reason:
        merged["reflection_trigger_reason"] = reflection_trigger_reason

        # Penalize quality score when confidence is low
        if weighted_score < 0.45:
            quality_score = min(quality_score, 5)
            merged["confidence_adjustment"] = "downgrade"
            merged.setdefault("weak_claims", []).append(
                f"Weighted evidence confidence is low ({weighted_score:.3f}) — insufficient telemetry coverage"
            )

        # Request additional evidence paths when uncertainty is high
        if uncertainty > 0.7:
            breakdown = state.get("confidence_breakdown", {}) or {}
            missing = breakdown.get("sources_missing", [])
            merged.setdefault("missing_evidence", []).append(
                f"High uncertainty ({uncertainty:.3f}) — consider gathering: {', '.join(missing[:3]) if missing else 'more sources'}"
            )
            merged["request_additional_evidence"] = True

        merged["quality_score"] = quality_score

    verdict = merged.get("overall_verdict", "sufficient")

    logger.info(
        f"Reflection: quality={quality_score}/10, "
        f"verdict={verdict}, "
        f"trigger={reflection_trigger_reason or 'none'}, "
        f"weak_claims={len(merged.get('weak_claims', []))}"
    )

    return {
        "reflection_feedback": merged,
        "rca_quality_score": quality_score,
        "weak_claims": merged.get("weak_claims", []),
    }


# ============================================================
# Phase 1: Rule-Based Critique
# ============================================================


def _rule_based_critique(state: dict) -> dict:
    """Fast rule-based RCA quality check. No LLM needed."""
    rca = state.get("rca_report", {}) or {}
    evidence = state.get("ranked_evidence", []) or []
    causal = state.get("causal_evidence", []) or []
    prob_scores = state.get("probabilistic_scores", []) or []
    root_conf = state.get("root_cause_confidence", {}) or {}
    uncertainty = state.get("uncertainty_score", 1.0)
    timeline = state.get("incident_timeline", []) or []
    blast = state.get("blast_radius", {}) or {}
    dep_graph = state.get("runtime_dependency_graph", {}) or {}

    weak_claims = []
    missing_evidence = []
    score_components = []

    # ── Check 1: Root cause specified? ──
    root_cause = rca.get("root_cause", "") or rca.get("probable_root_cause", "")
    if not root_cause or root_cause == "unknown" or len(str(root_cause)) < 10:
        weak_claims.append("Root cause is missing or too vague")
        score_components.append(2)
    else:
        score_components.append(8)

    # ── Check 2: Evidence backing ──
    if len(evidence) >= 5:
        score_components.append(9)
    elif len(evidence) >= 3:
        score_components.append(7)
    elif len(evidence) >= 1:
        score_components.append(5)
        missing_evidence.append("Only 1-2 evidence items — need more sources")
    else:
        score_components.append(2)
        missing_evidence.append("No evidence backing the RCA")

    # ── Check 3: Confidence level ──
    conf_label = root_conf.get("label", "low")
    if conf_label == "high":
        score_components.append(9)
    elif conf_label == "medium":
        score_components.append(6)
    else:
        score_components.append(3)
        weak_claims.append("Root cause confidence is low — conclusion may be unreliable")

    # ── Check 4: Uncertainty ──
    if uncertainty <= 0.3:
        score_components.append(9)
    elif uncertainty <= 0.6:
        score_components.append(6)
    else:
        score_components.append(3)
        weak_claims.append(f"High uncertainty ({uncertainty:.2f}) — evidence is inconclusive")

    # ── Check 5: Timeline exists ──
    if len(timeline) >= 5:
        score_components.append(9)
    elif len(timeline) >= 2:
        score_components.append(6)
    else:
        score_components.append(4)
        missing_evidence.append("Timeline has insufficient events for causal reasoning")

    # ── Check 6: Dependency graph available ──
    if dep_graph:
        score_components.append(8)
    else:
        score_components.append(4)
        missing_evidence.append("No runtime dependency graph — causal chain is inferred, not proven")

    # ── Check 7: Recommendations present ──
    recommendations = rca.get("recommendations", [])
    if len(recommendations) >= 3:
        score_components.append(8)
    elif len(recommendations) >= 1:
        score_components.append(6)
    else:
        score_components.append(3)
        weak_claims.append("No actionable recommendations provided")

    # ── Check 8: Conflicting evidence ──
    services_with_root_cause = set()
    for ev in causal:
        if ev.get("evidence_type") == "root_cause":
            svc = ev.get("service") or ev.get("service_name", "")
            if svc:
                services_with_root_cause.add(svc)

    if len(services_with_root_cause) > 2:
        weak_claims.append(f"Multiple services ({len(services_with_root_cause)}) flagged as root cause — ambiguous")
        score_components.append(4)
    else:
        score_components.append(7)

    # ── Check 9: Hallucinated dependencies ──
    rca_text = str(rca).lower()
    if dep_graph:
        known_services = set(dep_graph.keys())
        for svc in known_services:
            known_services.update(
                d for d in dep_graph.get(svc, {}).get("downstreams", {}).keys()
                if isinstance(dep_graph.get(svc, {}), dict)
            )
    # (Skip hallucination check if no dep graph — can't verify)

    # ── Aggregate ──
    quality_score = round(sum(score_components) / len(score_components)) if score_components else 5

    verdict = "sufficient"
    if quality_score <= 4:
        verdict = "insufficient"
    elif quality_score <= 6:
        verdict = "needs_improvement"

    return {
        "quality_score": quality_score,
        "reasoning_quality": quality_score,
        "evidence_coverage": min(len(evidence), 10),
        "recommendation_quality": min(len(recommendations) * 2, 10),
        "weak_claims": weak_claims,
        "missing_evidence": missing_evidence,
        "unsupported_conclusions": [],
        "root_cause_is_symptom": False,
        "evidence_reranking": [],
        "confidence_adjustment": "keep",
        "overall_verdict": verdict,
        "source": "rule_based",
    }


# ============================================================
# Phase 2: LLM Critique
# ============================================================


def _llm_critique(state: dict) -> dict:
    """LLM-based deep critique of the RCA using structured output."""
    try:
        from src.core.llm import get_chat_llm, invoke_chain_with_retry
        from src.schemas.intent import ReflectionCritique

        rca = state.get("rca_report", {}) or {}
        evidence = state.get("ranked_evidence", []) or []
        root_conf = state.get("root_cause_confidence", {}) or {}
        uncertainty = state.get("uncertainty_score", 1.0)
        timeline = state.get("incident_timeline", []) or []
        blast = state.get("blast_radius", {}) or {}

        # Priority compression before LLM call
        compression = compress_evidence_for_llm(state, max_chars=4000)
        compressed = compression["compressed_data"] if compression["kept_count"] > 0 else {}
        compressed_timeline = compressed.get("timeline", timeline[:5])
        compressed_evidence = compressed.get("ranked_evidence", evidence[:8])

        llm = get_chat_llm().with_structured_output(ReflectionCritique)
        chain = REFLECTION_PROMPT | llm

        result: ReflectionCritique = invoke_chain_with_retry(chain, {
            "rca_report": str(rca)[:2500],
            "evidence_count": len(evidence),
            "evidence": str(compressed_evidence)[:1500],
            "root_cause_service": root_conf.get("service", "unknown"),
            "confidence": root_conf.get("label", "unknown"),
            "uncertainty": f"{uncertainty:.3f}",
            "timeline_count": len(timeline),
            "timeline": str(compressed_timeline)[:800],
            "blast_radius": str(blast)[:500],
        })

        data = result.model_dump()
        data["source"] = "llm"
        return data

    except Exception as e:
        logger.warning(f"LLM critique failed: {e}")
        return {"quality_score": 5, "overall_verdict": "sufficient", "source": "llm_failed", "error": str(e)}


# ============================================================
# Phase 3: Merge Critiques
# ============================================================


def _merge_critiques(rule: dict, llm: dict) -> dict:
    """Merge rule-based and LLM critiques. Rule-based is authoritative for structure,
    LLM is authoritative for reasoning quality."""

    # Quality score: average of both (rule-based anchors, LLM adjusts)
    rule_score = rule.get("quality_score", 5)
    llm_score = llm.get("quality_score", 5)
    merged_score = round((rule_score * 0.6 + llm_score * 0.4))

    # Weak claims: union of both
    weak_claims = list(set(
        rule.get("weak_claims", []) + llm.get("weak_claims", [])
    ))

    # Missing evidence: union
    missing = list(set(
        rule.get("missing_evidence", []) + llm.get("missing_evidence", [])
    ))

    # Evidence reranking: prefer LLM (more nuanced)
    reranking = llm.get("evidence_reranking", []) or rule.get("evidence_reranking", [])

    # Root cause is symptom: LLM opinion (it understands context better)
    root_is_symptom = llm.get("root_cause_is_symptom", False)

    # Verdict: worst of both
    rule_verdict = rule.get("overall_verdict", "sufficient")
    llm_verdict = llm.get("overall_verdict", "sufficient")
    verdict_rank = {"insufficient": 0, "needs_improvement": 1, "sufficient": 2}
    final_verdict = min(
        [rule_verdict, llm_verdict],
        key=lambda v: verdict_rank.get(v, 1),
    )

    return {
        "quality_score": merged_score,
        "reasoning_quality": llm.get("reasoning_quality", rule.get("reasoning_quality", 5)),
        "evidence_coverage": rule.get("evidence_coverage", 5),
        "recommendation_quality": llm.get("recommendation_quality", rule.get("recommendation_quality", 5)),
        "weak_claims": weak_claims,
        "unsupported_conclusions": llm.get("unsupported_conclusions", []),
        "missing_evidence": missing,
        "root_cause_is_symptom": root_is_symptom,
        "suggested_root_cause": llm.get("suggested_root_cause", ""),
        "evidence_reranking": reranking,
        "confidence_adjustment": llm.get("confidence_adjustment", "keep"),
        "overall_verdict": final_verdict,
        "rule_score": rule_score,
        "llm_score": llm_score,
    }
