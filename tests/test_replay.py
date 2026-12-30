"""
Replay Evaluation Tests
========================
Runs the replay evaluation against all incidents in evaluation/incidents/
and asserts that all metrics meet the pass threshold.

These tests prove that changes did not break RCA quality.

Run:
    python -m pytest tests/test_replay.py -v
    python evaluation/run_replay.py --verbose   (for human-readable output)
"""
import json
import sys
from pathlib import Path

import pytest

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_INCIDENTS_DIR = Path(__file__).parent.parent / "evaluation" / "incidents"
_PASS_THRESHOLD = 0.80


def _load_incidents() -> list[dict]:
    return [
        json.loads(f.read_text(encoding="utf-8"))
        for f in sorted(_INCIDENTS_DIR.glob("*.json"))
    ]


def _incident_ids() -> list[str]:
    return [f.stem for f in sorted(_INCIDENTS_DIR.glob("*.json"))]


# ── Per-incident parametrized tests ──────────────────────────────────────────

@pytest.mark.parametrize("incident_id", _incident_ids())
def test_intent_classification(incident_id: str) -> None:
    """Intent router must classify each incident to the expected mode."""
    from evaluation.run_replay import _eval_intent
    incident = json.loads((_INCIDENTS_DIR / f"{incident_id}.json").read_text())
    passed, expected, predicted = _eval_intent(incident)
    assert passed, (
        f"[{incident_id}] Intent mismatch: expected={expected} predicted={predicted}\n"
        f"  query: {incident.get('query')}"
    )


@pytest.mark.parametrize("incident_id", [
    iid for iid in _incident_ids()
    if json.loads((_INCIDENTS_DIR / f"{iid}.json").read_text()).get("expected_t0_signal")
])
def test_t0_detection(incident_id: str) -> None:
    """T0 detector must identify the correct root-cause signal."""
    from evaluation.run_replay import _eval_t0
    incident = json.loads((_INCIDENTS_DIR / f"{incident_id}.json").read_text())
    passed, expected, predicted = _eval_t0(incident)
    assert passed, (
        f"[{incident_id}] T0 mismatch: expected={expected} predicted={predicted}\n"
        f"  query: {incident.get('query')}"
    )


@pytest.mark.parametrize("incident_id", [
    iid for iid in _incident_ids()
    if json.loads((_INCIDENTS_DIR / f"{iid}.json").read_text()).get("expected_root_service")
])
def test_dependency_pivot(incident_id: str) -> None:
    """Dependency pivot must identify the correct root service."""
    from evaluation.run_replay import _eval_pivot
    incident = json.loads((_INCIDENTS_DIR / f"{incident_id}.json").read_text())
    passed, expected, predicted = _eval_pivot(incident)
    assert passed, (
        f"[{incident_id}] Pivot mismatch: expected={expected} predicted={predicted}\n"
        f"  query: {incident.get('query')}"
    )


@pytest.mark.parametrize("incident_id", [
    iid for iid in _incident_ids()
    if json.loads((_INCIDENTS_DIR / f"{iid}.json").read_text()).get("expected_intent") == "FULL_INCIDENT"
])
def test_rca_completeness(incident_id: str) -> None:
    """RCA generator must produce a complete RCA for full-incident queries."""
    from evaluation.run_replay import _eval_rca_completeness
    incident = json.loads((_INCIDENTS_DIR / f"{incident_id}.json").read_text())
    score, missing = _eval_rca_completeness(incident)
    assert score >= 0.70, (
        f"[{incident_id}] RCA completeness too low: score={score:.2f}\n"
        f"  missing fields: {missing}\n"
        f"  query: {incident.get('query')}"
    )


# ── Aggregate metrics test ────────────────────────────────────────────────────

def test_all_metrics_pass_threshold() -> None:
    """
    Aggregate test: all metrics must be >= PASS_THRESHOLD across all incidents.
    This is the gate test before production deployment.
    """
    from evaluation.run_replay import (
        _eval_intent, _eval_t0, _eval_pivot, _eval_rca_completeness,
    )

    incidents = _load_incidents()
    assert incidents, "No incidents found in evaluation/incidents/"

    intent_results, t0_results, pivot_results, rca_scores = [], [], [], []

    for incident in incidents:
        ip, _, _ = _eval_intent(incident)
        intent_results.append(ip)

        if incident.get("expected_t0_signal"):
            tp, _, _ = _eval_t0(incident)
            t0_results.append(tp)

        if incident.get("expected_root_service"):
            pp, _, _ = _eval_pivot(incident)
            pivot_results.append(pp)

        if incident.get("expected_intent") == "FULL_INCIDENT":
            score, _ = _eval_rca_completeness(incident)
            rca_scores.append(score)

    def _acc(results: list[bool]) -> float:
        return sum(results) / len(results) if results else 1.0

    intent_acc = _acc(intent_results)
    t0_acc     = _acc(t0_results)
    pivot_acc  = _acc(pivot_results)
    rca_avg    = sum(rca_scores) / len(rca_scores) if rca_scores else 1.0

    failures = []
    if intent_acc < _PASS_THRESHOLD:
        failures.append(f"intent_accuracy={intent_acc:.0%} < {_PASS_THRESHOLD:.0%}")
    if t0_acc < _PASS_THRESHOLD:
        failures.append(f"t0_accuracy={t0_acc:.0%} < {_PASS_THRESHOLD:.0%}")
    if pivot_acc < _PASS_THRESHOLD:
        failures.append(f"root_service_accuracy={pivot_acc:.0%} < {_PASS_THRESHOLD:.0%}")
    if rca_avg < _PASS_THRESHOLD:
        failures.append(f"rca_completeness={rca_avg:.2f} < {_PASS_THRESHOLD:.2f}")

    assert not failures, (
        "Replay evaluation FAILED — metrics below threshold:\n"
        + "\n".join(f"  - {f}" for f in failures)
    )


# ── Incident fixture validation ───────────────────────────────────────────────

@pytest.mark.parametrize("incident_id", _incident_ids())
def test_incident_fixture_schema(incident_id: str) -> None:
    """Each incident fixture must have all required fields."""
    incident = json.loads((_INCIDENTS_DIR / f"{incident_id}.json").read_text())
    required = ("id", "query", "expected_intent", "ranked_evidence", "timeline",
                "dependency_map", "agent_findings")
    for field in required:
        assert field in incident, f"[{incident_id}] missing required field: {field}"
    assert incident["id"] == incident_id, f"[{incident_id}] id mismatch"
