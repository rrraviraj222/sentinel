"""
Replay Evaluation Runner
=========================
Evaluates the intelligence pipeline against saved incident fixtures.

Usage:
    python evaluation/run_replay.py
    python evaluation/run_replay.py --incidents evaluation/incidents/incident_001.json
    python evaluation/run_replay.py --verbose

Metrics reported:
    - intent_accuracy          (correct InvestigationMode classification)
    - root_service_accuracy    (correct root service identified)
    - t0_accuracy              (correct T0 signal identified)
    - pivot_accuracy           (correct pivot count)
    - rca_completeness_score   (FinalRCA has all required fields)

Exit code:
    0 if all metrics >= threshold (default 0.80)
    1 otherwise
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_INCIDENTS_DIR = Path(__file__).parent / "incidents"
_PASS_THRESHOLD = 0.80   # 80% accuracy required to pass


# ── Evaluation helpers ────────────────────────────────────────────────────────

def _load_incidents(paths: list[str] | None = None) -> list[dict]:
    if paths:
        files = [Path(p) for p in paths]
    else:
        files = sorted(_INCIDENTS_DIR.glob("*.json"))
    incidents = []
    for f in files:
        try:
            incidents.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception as e:
            print(f"  [WARN] Failed to load {f}: {e}")
    return incidents


def _eval_intent(incident: dict) -> tuple[bool, str, str]:
    """Evaluate intent classification against expected_intent."""
    from src.graph.routers.intent_router import route_intent, ROUTE_FULL_INCIDENT
    from src.schemas.intent import InvestigationMode

    query = incident.get("query") or ""
    expected = incident.get("expected_intent") or ""

    state = {"raw_input": query}
    predicted_route = route_intent(state)
    predicted_mode = state.get("investigation_mode") or predicted_route.upper().replace("-", "_")

    # Normalize: route strings like "full_incident" → "FULL_INCIDENT"
    predicted_norm = predicted_route.upper().replace("-", "_")
    expected_norm  = expected.upper().replace("-", "_")

    passed = predicted_norm == expected_norm
    return passed, expected_norm, predicted_norm


def _eval_t0(incident: dict) -> tuple[bool, str | None, str | None]:
    """Evaluate T0 signal detection against expected_t0_signal."""
    from src.intelligence.t0.detector import detect

    expected_signal = incident.get("expected_t0_signal")
    ranked_evidence = incident.get("ranked_evidence") or []
    timeline        = incident.get("timeline") or []
    agent_findings  = incident.get("agent_findings") or []

    if not expected_signal:
        return True, None, None   # no T0 expected — skip

    result = detect(
        ranked_evidence=ranked_evidence,
        timeline=timeline,
        agent_findings=agent_findings,
    )
    predicted_signal = result.get("t0_signal") or ""
    passed = predicted_signal.lower() == expected_signal.lower()
    return passed, expected_signal, predicted_signal


def _eval_pivot(incident: dict) -> tuple[bool, str | None, str | None]:
    """Evaluate dependency pivot root service against expected_root_service."""
    from src.intelligence.dependency.pivot import pivot

    expected_root = incident.get("expected_root_service")
    if expected_root is None:
        return True, None, None   # no pivot expected — skip

    ranked_evidence = incident.get("ranked_evidence") or []
    timeline        = incident.get("timeline") or []
    agent_findings  = incident.get("agent_findings") or []
    dep_map         = incident.get("dependency_map") or {"edges": []}

    # Build t0_candidate from ranked evidence
    t0_candidate = {}
    if ranked_evidence:
        top = ranked_evidence[0]
        t0_candidate = {
            "t0_service": incident.get("reported_service") or top.get("service") or "",
            "t0_signal":  top.get("signal_type") or "",
        }

    result = pivot(
        t0_candidate=t0_candidate,
        ranked_evidence=ranked_evidence,
        timeline=timeline,
        agent_findings=agent_findings,
        dependency_map=dep_map,
    )
    predicted_root = result.get("root_service") or ""
    passed = predicted_root.lower() == expected_root.lower()
    return passed, expected_root, predicted_root


def _eval_rca_completeness(incident: dict) -> tuple[float, list[str]]:
    """
    Evaluate RCA completeness by running the generator and grader.
    Returns (score 0.0-1.0, list of missing fields).
    """
    from src.agents.rca.generator import generate
    from src.agents.rca.grader import grade

    ranked_evidence = incident.get("ranked_evidence") or []
    timeline        = incident.get("timeline") or []
    agent_findings  = incident.get("agent_findings") or []
    reported        = incident.get("reported_service") or ""
    expected_root   = incident.get("expected_root_service") or reported

    # Build t0_candidate
    t0_candidate = {}
    if ranked_evidence:
        top = ranked_evidence[0]
        t0_candidate = {
            "t0_service":   expected_root or top.get("service") or "",
            "t0_signal":    incident.get("expected_t0_signal") or top.get("signal_type") or "",
            "t0_timestamp": top.get("timestamp") or "",
            "confidence":   incident.get("expected_confidence") or "medium",
            "reason":       f"T0 at {top.get('service')} [{top.get('signal_type')}]",
        }

    # Build causal chain
    causal_chain = [
        {"service": svc, "score": 8 if svc == expected_root else 3,
         "signals": [], "role": "upstream" if svc == expected_root else "reported", "summary": ""}
        for svc in (incident.get("expected_causal_chain") or [reported] if reported else [])
    ]

    rca = generate(
        reported_service=reported,
        root_service=expected_root,
        ranked_evidence=ranked_evidence,
        timeline=timeline,
        t0_candidate=t0_candidate,
        causal_chain=causal_chain,
        agent_findings=agent_findings,
        budget_status={},
    )

    grade_result = grade(rca)
    missing = grade_result.get("missing_fields") or []
    decision = grade_result.get("decision") or "not_answerable"

    score_map = {"sufficient": 1.0, "low_confidence": 0.7, "needs_more_evidence": 0.4, "not_answerable": 0.0}
    score = score_map.get(decision, 0.0)

    # Partial credit: reduce score by 0.1 per missing field
    score = max(0.0, score - len(missing) * 0.1)
    return round(score, 2), missing


# ── Result printer ────────────────────────────────────────────────────────────

def _print_result(
    incident: dict,
    intent_pass: bool, intent_exp: str, intent_pred: str,
    t0_pass: bool, t0_exp, t0_pred,
    pivot_pass: bool, pivot_exp, pivot_pred,
    rca_score: float, rca_missing: list[str],
    verbose: bool,
) -> None:
    iid = incident.get("id", "?")
    query = incident.get("query", "")[:60]
    overall = all([intent_pass, t0_pass, pivot_pass, rca_score >= 0.7])
    status = "PASS" if overall else "FAIL"

    print(f"\n{'─' * 70}")
    print(f"  [{status}]  [{iid}]  {query}")
    print(f"{'─' * 70}")
    print(f"  Intent:      {'OK' if intent_pass else 'FAIL'}  expected={intent_exp}  predicted={intent_pred}")

    if t0_exp is not None:
        print(f"  T0 signal:   {'OK' if t0_pass else 'FAIL'}  expected={t0_exp}  predicted={t0_pred}")
    else:
        print(f"  T0 signal:   SKIP  (not applicable)")

    if pivot_exp is not None:
        print(f"  Root svc:    {'OK' if pivot_pass else 'FAIL'}  expected={pivot_exp}  predicted={pivot_pred}")
    else:
        print(f"  Root svc:    SKIP  (not applicable)")

    rca_label = "OK" if rca_score >= 0.7 else ("WARN" if rca_score >= 0.4 else "FAIL")
    print(f"  RCA score:   {rca_label}  {rca_score:.2f}")
    if rca_missing and verbose:
        print(f"  RCA missing: {', '.join(rca_missing)}")


# ── Main ──────────────────────────────────────────────────────────────────────

def run(incident_paths: list[str] | None = None, verbose: bool = False) -> int:
    incidents = _load_incidents(incident_paths)
    if not incidents:
        print("No incidents found.")
        return 1

    print(f"\n{'=' * 70}")
    print(f"  RCA Replay Evaluation -- {len(incidents)} incident(s)")
    print(f"{'=' * 70}")

    results = {
        "intent":  {"pass": 0, "total": 0},
        "t0":      {"pass": 0, "total": 0},
        "pivot":   {"pass": 0, "total": 0},
        "rca":     {"scores": []},
    }

    for incident in incidents:
        # Intent
        intent_pass, intent_exp, intent_pred = _eval_intent(incident)
        results["intent"]["total"] += 1
        if intent_pass:
            results["intent"]["pass"] += 1

        # T0
        t0_pass, t0_exp, t0_pred = _eval_t0(incident)
        if t0_exp is not None:
            results["t0"]["total"] += 1
            if t0_pass:
                results["t0"]["pass"] += 1

        # Pivot
        pivot_pass, pivot_exp, pivot_pred = _eval_pivot(incident)
        if pivot_exp is not None:
            results["pivot"]["total"] += 1
            if pivot_pass:
                results["pivot"]["pass"] += 1

        # RCA completeness (only for FULL_INCIDENT)
        rca_score, rca_missing = 1.0, []
        if incident.get("expected_intent") == "FULL_INCIDENT":
            rca_score, rca_missing = _eval_rca_completeness(incident)
        results["rca"]["scores"].append(rca_score)

        _print_result(
            incident,
            intent_pass, intent_exp, intent_pred,
            t0_pass, t0_exp, t0_pred,
            pivot_pass, pivot_exp, pivot_pred,
            rca_score, rca_missing,
            verbose,
        )

    # ── Summary metrics ───────────────────────────────────────────────────────
    def _acc(r: dict) -> float:
        return r["pass"] / r["total"] if r["total"] > 0 else 1.0

    intent_acc = _acc(results["intent"])
    t0_acc     = _acc(results["t0"])
    pivot_acc  = _acc(results["pivot"])
    rca_scores = results["rca"]["scores"]
    rca_avg    = sum(rca_scores) / len(rca_scores) if rca_scores else 1.0

    print(f"\n{'=' * 70}")
    print("  METRICS SUMMARY")
    print(f"{'=' * 70}")
    print(f"  Intent accuracy:          {intent_acc:.0%}  ({results['intent']['pass']}/{results['intent']['total']})")
    print(f"  T0 signal accuracy:       {t0_acc:.0%}  ({results['t0']['pass']}/{results['t0']['total']})")
    print(f"  Root-service accuracy:    {pivot_acc:.0%}  ({results['pivot']['pass']}/{results['pivot']['total']})")
    print(f"  RCA completeness (avg):   {rca_avg:.2f}")
    print(f"{'─' * 70}")

    all_pass = all([
        intent_acc >= _PASS_THRESHOLD,
        t0_acc     >= _PASS_THRESHOLD,
        pivot_acc  >= _PASS_THRESHOLD,
        rca_avg    >= _PASS_THRESHOLD,
    ])

    if all_pass:
        print(f"  ALL METRICS PASS (threshold: {_PASS_THRESHOLD:.0%})")
    else:
        print(f"  SOME METRICS BELOW THRESHOLD ({_PASS_THRESHOLD:.0%})")
        if intent_acc < _PASS_THRESHOLD:
            print(f"     - intent_accuracy {intent_acc:.0%} < {_PASS_THRESHOLD:.0%}")
        if t0_acc < _PASS_THRESHOLD:
            print(f"     - t0_accuracy {t0_acc:.0%} < {_PASS_THRESHOLD:.0%}")
        if pivot_acc < _PASS_THRESHOLD:
            print(f"     - root_service_accuracy {pivot_acc:.0%} < {_PASS_THRESHOLD:.0%}")
        if rca_avg < _PASS_THRESHOLD:
            print(f"     - rca_completeness {rca_avg:.2f} < {_PASS_THRESHOLD:.2f}")

    print(f"{'=' * 70}\n")
    return 0 if all_pass else 1


if __name__ == "__main__":
    # Force UTF-8 output on Windows when running directly
    if sys.platform == "win32":
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="RCA replay evaluation runner")
    parser.add_argument(
        "--incidents", nargs="*",
        help="Paths to specific incident JSON files (default: all in evaluation/incidents/)",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Show missing RCA fields and extra detail",
    )
    parser.add_argument(
        "--threshold", type=float, default=_PASS_THRESHOLD,
        help=f"Pass threshold 0.0-1.0 (default: {_PASS_THRESHOLD})",
    )
    args = parser.parse_args()
    _PASS_THRESHOLD = args.threshold
    sys.exit(run(incident_paths=args.incidents, verbose=args.verbose))
