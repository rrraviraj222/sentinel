"""
T0 Confidence Calibrator
==========================
Tracks historical accuracy of T0 predictions by signal type and method.
Uses this to calibrate future confidence scores.

Data stored in: artifacts/t0_detector/calibration.json
Updated after each investigation when user feedback is provided.
"""
from __future__ import annotations

import json
from pathlib import Path
from datetime import datetime, timezone

_CALIBRATION_PATH = Path("artifacts/t0_detector/calibration.json")

# Default accuracy when no historical data exists (conservative)
_DEFAULT_ACCURACY = 0.50

# Minimum observations before calibration kicks in
_MIN_OBSERVATIONS = 5


def load_calibration() -> dict:
    """Load calibration data from disk."""
    if not _CALIBRATION_PATH.exists():
        return {"by_signal": {}, "by_method": {}}
    try:
        return json.loads(_CALIBRATION_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"by_signal": {}, "by_method": {}}


def calibrate_confidence(
    raw_confidence: float,
    signal_type: str,
    detection_method: str,
) -> tuple[float, str]:
    """
    Adjust raw confidence using historical accuracy data.

    Returns (calibrated_confidence, explanation).

    If insufficient historical data, returns raw confidence unchanged.
    """
    cal = load_calibration()

    signal_data = cal.get("by_signal", {}).get(signal_type.lower(), {})
    method_data = cal.get("by_method", {}).get(detection_method, {})

    signal_accuracy = signal_data.get("accuracy", _DEFAULT_ACCURACY)
    signal_total = signal_data.get("total", 0)

    method_accuracy = method_data.get("accuracy", _DEFAULT_ACCURACY)
    method_total = method_data.get("total", 0)

    has_signal_data = signal_total >= _MIN_OBSERVATIONS
    has_method_data = method_total >= _MIN_OBSERVATIONS

    if not has_signal_data and not has_method_data:
        return raw_confidence, "no calibration data available"

    calibrated = raw_confidence
    explanation_parts = []

    if has_signal_data:
        calibrated *= signal_accuracy / _DEFAULT_ACCURACY
        explanation_parts.append(
            f"signal={signal_type} accuracy={signal_accuracy:.0%} "
            f"(from {signal_total} observations)"
        )

    if has_method_data:
        calibrated *= method_accuracy / _DEFAULT_ACCURACY
        explanation_parts.append(
            f"method={detection_method} accuracy={method_accuracy:.0%} "
            f"(from {method_total} observations)"
        )

    calibrated = max(0.10, min(0.95, calibrated))
    explanation = "Calibrated: " + ", ".join(explanation_parts)

    return calibrated, explanation


def record_outcome(
    signal_type: str,
    detection_method: str,
    was_correct: bool,
) -> None:
    """
    Record whether a T0 prediction was correct.
    Call this when user provides feedback on an investigation.
    """
    cal = load_calibration()

    for key, category in [
        (signal_type.lower(), "by_signal"),
        (detection_method, "by_method"),
    ]:
        if key not in cal[category]:
            cal[category][key] = {"total": 0, "confirmed": 0, "accuracy": _DEFAULT_ACCURACY}

        cal[category][key]["total"] += 1
        if was_correct:
            cal[category][key]["confirmed"] += 1

        total = cal[category][key]["total"]
        confirmed = cal[category][key]["confirmed"]
        cal[category][key]["accuracy"] = round(confirmed / total, 3) if total > 0 else _DEFAULT_ACCURACY

    cal["last_updated"] = datetime.now(timezone.utc).isoformat()

    _CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
    _CALIBRATION_PATH.write_text(json.dumps(cal, indent=2), encoding="utf-8")
