"""
RCA Feedback Learning
======================
After a human reviews and corrects an RCA, store the feedback.
Use stored feedback to improve future failure classification scoring.

Storage: artifacts/feedback/rca_feedback.jsonl (one JSON per line)
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from src.common.logger import get_logger

logger = get_logger()

_FEEDBACK_PATH = Path("artifacts/feedback/rca_feedback.jsonl")


# ── Write feedback ────────────────────────────────────────────────────────────

def store_rca_feedback(
    investigation_id: str,
    service: str,
    predicted_root_cause: str,
    confirmed_root_cause: str,
    predicted_category: str,
    confirmed_category: str,
    missed_signals: list[str],
    false_symptoms: list[str],
    correct_action_items: list[str],
    reviewer: str = "human",
) -> None:
    """
    Store human-reviewed RCA correction for future learning.

    Args:
        investigation_id:    ID of the investigation being corrected
        service:             Service that had the incident
        predicted_root_cause: What the AI said was root cause
        confirmed_root_cause: What the human confirmed as root cause
        predicted_category:  Failure category AI predicted
        confirmed_category:  Failure category human confirmed
        missed_signals:      Evidence the AI missed
        false_symptoms:      Things AI ranked as root cause that were symptoms
        correct_action_items: Action items the human confirmed as correct
        reviewer:            Who reviewed (default: human)
    """
    _FEEDBACK_PATH.parent.mkdir(parents=True, exist_ok=True)

    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "investigation_id": investigation_id,
        "service": service,
        "reviewer": reviewer,
        "predicted_root_cause": predicted_root_cause,
        "confirmed_root_cause": confirmed_root_cause,
        "predicted_category": predicted_category,
        "confirmed_category": confirmed_category,
        "correct": predicted_category == confirmed_category,
        "missed_signals": missed_signals or [],
        "false_symptoms": false_symptoms or [],
        "correct_action_items": correct_action_items or [],
    }

    with _FEEDBACK_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")

    logger.info(
        f"[feedback] stored investigation_id={investigation_id} "
        f"service={service} correct={record['correct']} "
        f"predicted={predicted_category} confirmed={confirmed_category}"
    )


# ── Read feedback ─────────────────────────────────────────────────────────────

def load_feedback(service: str | None = None, limit: int = 200) -> list[dict]:
    """Load stored feedback records, optionally filtered by service."""
    if not _FEEDBACK_PATH.exists():
        return []
    records = []
    try:
        with _FEEDBACK_PATH.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if service is None or rec.get("service") == service:
                        records.append(rec)
                except Exception:
                    continue
    except Exception as e:
        logger.warning(f"[feedback] load failed: {e}")
    return records[-limit:]


# ── Score adjustment from feedback ───────────────────────────────────────────

def get_score_adjustments(service: str) -> dict:
    """
    Compute score adjustments for a service based on past feedback.

    Returns:
    {
        "category_boosts": {category: float},   # categories that were confirmed correct
        "category_penalties": {category: float}, # categories that were false positives
        "missed_signal_patterns": [str],         # patterns the AI missed
    }
    """
    records = load_feedback(service=service)
    if not records:
        return {"category_boosts": {}, "category_penalties": {}, "missed_signal_patterns": []}

    boosts: dict[str, float]   = {}
    penalties: dict[str, float] = {}
    missed_patterns: list[str]  = []

    for rec in records:
        confirmed = rec.get("confirmed_category", "")
        predicted = rec.get("predicted_category", "")
        false_syms = rec.get("false_symptoms", [])
        missed = rec.get("missed_signals", [])

        # Boost confirmed categories
        if confirmed and rec.get("correct"):
            boosts[confirmed] = boosts.get(confirmed, 0.0) + 0.05

        # Penalise categories that were false positives
        for sym in false_syms:
            penalties[sym] = penalties.get(sym, 0.0) + 0.05

        # Collect missed signal patterns
        missed_patterns.extend(missed[:3])

    # Cap adjustments
    boosts   = {k: min(v, 0.20) for k, v in boosts.items()}
    penalties = {k: min(v, 0.20) for k, v in penalties.items()}

    logger.info(
        f"[feedback] adjustments for service={service} "
        f"boosts={boosts} penalties={penalties} "
        f"missed_patterns={len(missed_patterns)}"
    )

    return {
        "category_boosts": boosts,
        "category_penalties": penalties,
        "missed_signal_patterns": list(set(missed_patterns))[:10],
    }


def apply_feedback_adjustments(
    classified_evidence: list[dict],
    service: str,
) -> list[dict]:
    """
    Apply feedback-derived score adjustments to classified evidence.
    Called after classify_evidence_batch in normalize_evidence_node.
    """
    adjustments = get_score_adjustments(service)
    boosts   = adjustments["category_boosts"]
    penalties = adjustments["category_penalties"]

    if not boosts and not penalties:
        return classified_evidence

    for item in classified_evidence:
        cat = item.get("failure_category", "")
        score = float(item.get("failure_score", 0.0) or 0.0)

        if cat in boosts:
            item["failure_score"] = min(1.0, round(score + boosts[cat], 3))
            item["failure_reason"] = item.get("failure_reason", "") + f":feedback_boost+{boosts[cat]}"

        if cat in penalties:
            item["failure_score"] = max(0.0, round(score - penalties[cat], 3))
            item["failure_reason"] = item.get("failure_reason", "") + f":feedback_penalty-{penalties[cat]}"

    return classified_evidence


# ── Feedback summary ──────────────────────────────────────────────────────────

def get_feedback_summary() -> dict:
    """Return aggregate accuracy stats across all stored feedback."""
    records = load_feedback()
    if not records:
        return {"total": 0, "accuracy": 0.0, "by_service": {}}

    total   = len(records)
    correct = sum(1 for r in records if r.get("correct"))
    by_service: dict[str, dict] = {}

    for rec in records:
        svc = rec.get("service", "unknown")
        if svc not in by_service:
            by_service[svc] = {"total": 0, "correct": 0}
        by_service[svc]["total"] += 1
        if rec.get("correct"):
            by_service[svc]["correct"] += 1

    return {
        "total": total,
        "accuracy": round(correct / total, 3) if total else 0.0,
        "by_service": {
            svc: {
                "total": v["total"],
                "accuracy": round(v["correct"] / v["total"], 3),
            }
            for svc, v in by_service.items()
        },
    }
