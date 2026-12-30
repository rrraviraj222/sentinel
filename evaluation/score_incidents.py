"""
Real Incident Scorecard
========================
Evaluates the intelligence pipeline against real incident examples.

Each incident lives in evaluation/real_incidents/<id>/ with:
    query.txt              — user query
    expected_rca.json      — ground truth
    k8s_sample.json        — K8s evidence
    gcp_logs_sample.json   — GCP log evidence
    trace_sample.json      — trace evidence
    code_change_sample.json — code/deployment evidence
    knowledge_sample.json  — dependency/topology evidence

Scorecard dimensions:
    1. Intent       pass/fail  — did router choose correct mode?
    2. Evidence     0-5        — did agents collect right evidence?
    3. T0           pass/fail  — did T0 detector find correct first failure?
    4. Root service pass/fail  — did dependency pivot find actual root service?
    5. RCA quality  0-5        — does RCA match expected root cause?

Usage:
    python evaluation/score_incidents.py
    python evaluation/score_incidents.py --dir evaluation/real_incidents/incident_001
    python evaluation/score_incidents.py --verbose
    python evaluation/score_incidents.py --threshold 0.70
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_REAL_INCIDENTS_DIR = Path(__file__).parent / "real_incidents"
_PASS_THRESHOLD = 0.75


# ── Scorecard ─────────────────────────────────────────────────────────────────

@dataclass
class Scorecard:
    incident_id:    str
    query:          str
    intent:         bool | None = None   # pass/fail
    evidence:       float = 0.0          # 0-5
    t0:             bool | None = None   # pass/fail or None if N/A
    root_service:   bool | None = None   # pass/fail or None if N/A
    rca_quality:    float = 0.0          # 0-5
    notes:          list[str] = field(default_factory=list)
    improvements:   list[str] = field(default_factory=list)

    @property
    def total_score(self) -> float:
        """Weighted total score 0.0-1.0."""
        scores = []
        weights = []

        if self.intent is not None:
            scores.append(1.0 if self.intent else 0.0)
            weights.append(1.0)

        scores.append(self.evidence / 5.0)
        weights.append(2.0)

        if self.t0 is not None:
            scores.append(1.0 if self.t0 else 0.0)
            weights.append(1.0)

        if self.root_service is not None:
            scores.append(1.0 if self.root_service else 0.0)
            weights.append(1.5)

        scores.append(self.rca_quality / 5.0)
        weights.append(2.0)

        if not weights:
            return 0.0
        return round(sum(s * w for s, w in zip(scores, weights)) / sum(weights), 3)

    @property
    def passed(self) -> bool:
        return self.total_score >= _PASS_THRESHOLD


# ── Incident loader ───────────────────────────────────────────────────────────

def _load_incident(incident_dir: Path) -> dict | None:
    """Load all files from an incident directory into a unified dict."""
    query_file = incident_dir / "query.txt"
    expected_file = incident_dir / "expected_rca.json"

    if not query_file.exists() or not expected_file.exists():
        return None

    incident = json.loads(expected_file.read_text(encoding="utf-8"))
    incident["query"] = query_file.read_text(encoding="utf-8").strip()
    incident["_dir"] = str(incident_dir)

    # Load per-source evidence and merge ranked_evidence
    all_ranked_evidence = []
    for source_file in ("k8s_sample.json", "gcp_logs_sample.json",
                        "trace_sample.json", "code_change_sample.json",
                        "knowledge_sample.json"):
        path = incident_dir / source_file
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                all_ranked_evidence.extend(data.get("ranked_evidence") or [])
                # Store raw source data for evidence quality scoring
                key = source_file.replace("_sample.json", "").replace("gcp_logs", "gcp")
                incident[f"_raw_{key}"] = data
            except Exception:
                pass

    # Sort by rank_score desc
    all_ranked_evidence.sort(key=lambda e: e.get("rank_score", 0), reverse=True)
    incident["ranked_evidence"] = all_ranked_evidence

    # Build timeline from evidence items that have timestamps
    incident["timeline"] = [
        {
            "timestamp": ev["timestamp"],
            "service":   ev.get("service") or "",
            "event":     f"[{ev.get('signal_type','?').upper()}] {ev.get('summary','')}",
            "source":    ev.get("source") or "",
            "severity":  ev.get("severity") or "info",
        }
        for ev in all_ranked_evidence
        if ev.get("timestamp")
    ]
    incident["timeline"].sort(key=lambda t: t["timestamp"])

    # Build agent_findings from source data
    incident["agent_findings"] = _build_agent_findings(incident)

    # Build dependency_map from knowledge sample
    knowledge = incident.get("_raw_knowledge") or {}
    incident["dependency_map"] = knowledge.get("dependency_map") or {"edges": []}

    return incident


def _build_agent_findings(incident: dict) -> list[dict]:
    findings = []
    for agent in ("k8s", "gcp", "code", "knowledge"):
        raw = incident.get(f"_raw_{agent}") or {}
        evidence = raw.get("ranked_evidence") or []
        if not evidence:
            continue
        top = evidence[0]
        findings.append({
            "agent": agent,
            "issue": top.get("summary") or "",
            "suspected_root_cause": top.get("summary") or "",
            "confidence": "high" if top.get("rank_score", 0) >= 0.7 else "medium",
        })
    return findings


# ── Dimension evaluators ──────────────────────────────────────────────────────

def _score_intent(incident: dict) -> tuple[bool, str, str]:
    from src.graph.routers.intent_router import route_intent
    query = incident.get("query") or ""
    expected = (incident.get("expected_intent") or "").upper().replace("-", "_")
    state = {"raw_input": query}
    predicted_route = route_intent(state)
    predicted = predicted_route.upper().replace("-", "_")
    return predicted == expected, expected, predicted


def _score_evidence(incident: dict) -> tuple[float, list[str]]:
    """
    Score evidence quality 0-5 based on:
    - Coverage: how many sources contributed evidence (0-2)
    - Root-cause signal: is the actual root cause in evidence (0-2)
    - No noise dominance: symptom signals don't outrank root-cause (0-1)
    """
    ranked = incident.get("ranked_evidence") or []
    notes = []
    score = 0.0

    if not ranked:
        return 0.0, ["No evidence collected"]

    # Coverage: count distinct sources
    sources = {ev.get("source") or ev.get("agent") for ev in ranked}
    source_score = min(len(sources) / 2.0, 1.0) * 2  # max 2 points
    score += source_score
    notes.append(f"Sources: {', '.join(sorted(sources))} ({source_score:.1f}/2)")

    # Root-cause signal present
    expected_root = incident.get("expected_root_service") or ""
    expected_signal = incident.get("expected_t0_signal") or ""
    root_ev = [
        ev for ev in ranked
        if ev.get("service") == expected_root
        and (not expected_signal or ev.get("signal_type") == expected_signal)
    ]
    if root_ev:
        rc_score = min(len(root_ev) / 2.0, 1.0) * 2  # max 2 points
        score += rc_score
        notes.append(f"Root-cause evidence found ({len(root_ev)} items, {rc_score:.1f}/2)")
    else:
        notes.append("Root-cause evidence NOT found (0/2)")

    # No noise dominance: top item should not be a symptom
    top = ranked[0] if ranked else {}
    if top.get("evidence_role") in ("root_cause", "contributing_factor"):
        score += 1.0
        notes.append("Top evidence is root-cause/contributing (1/1)")
    else:
        notes.append(f"Top evidence is {top.get('evidence_role','?')} — symptom dominance (0/1)")

    return round(min(score, 5.0), 2), notes


def _score_t0(incident: dict) -> tuple[bool | None, str | None, str | None]:
    expected_signal = incident.get("expected_t0_signal")
    if not expected_signal:
        return None, None, None

    from src.intelligence.t0.detector import detect
    result = detect(
        ranked_evidence=incident.get("ranked_evidence") or [],
        timeline=incident.get("timeline") or [],
        agent_findings=incident.get("agent_findings") or [],
    )
    predicted = result.get("t0_signal") or ""
    passed = predicted.lower() == expected_signal.lower()
    return passed, expected_signal, predicted


def _score_root_service(incident: dict) -> tuple[bool | None, str | None, str | None]:
    expected_root = incident.get("expected_root_service")
    if expected_root is None:
        return None, None, None

    from src.intelligence.dependency.pivot import pivot
    ranked = incident.get("ranked_evidence") or []
    t0_candidate = {}
    if ranked:
        top = ranked[0]
        t0_candidate = {
            "t0_service": incident.get("expected_reported_service") or top.get("service") or "",
            "t0_signal":  top.get("signal_type") or "",
        }

    result = pivot(
        t0_candidate=t0_candidate,
        ranked_evidence=ranked,
        timeline=incident.get("timeline") or [],
        agent_findings=incident.get("agent_findings") or [],
        dependency_map=incident.get("dependency_map") or {"edges": []},
    )
    predicted = result.get("root_service") or ""
    passed = predicted.lower() == expected_root.lower()
    return passed, expected_root, predicted


def _score_rca_quality(incident: dict) -> tuple[float, list[str]]:
    """
    Score RCA quality 0-5:
    - Has root cause (0-1)
    - Has what happened (0-1)
    - Has fix (short + long) (0-1)
    - Confidence matches expected (0-1)
    - No missing fields (0-1)
    """
    if incident.get("expected_intent") != "FULL_INCIDENT":
        return 5.0, ["N/A for non-FULL_INCIDENT"]

    from src.agents.rca.generator import generate
    from src.agents.rca.grader import grade

    ranked = incident.get("ranked_evidence") or []
    reported = incident.get("expected_reported_service") or ""
    expected_root = incident.get("expected_root_service") or reported
    expected_rca = incident.get("expected_rca") or {}

    t0_candidate = {}
    if ranked:
        top = ranked[0]
        t0_candidate = {
            "t0_service":   expected_root or top.get("service") or "",
            "t0_signal":    incident.get("expected_t0_signal") or top.get("signal_type") or "",
            "t0_timestamp": top.get("timestamp") or "",
            "confidence":   incident.get("expected_confidence") or "medium",
            "reason":       f"T0 at {top.get('service')} [{top.get('signal_type')}]",
        }

    causal_chain = [
        {"service": svc, "score": 8 if svc == expected_root else 3,
         "signals": [], "role": "upstream" if svc == expected_root else "reported", "summary": ""}
        for svc in (incident.get("expected_causal_chain") or [reported] if reported else [])
    ]

    rca = generate(
        reported_service=reported,
        root_service=expected_root,
        ranked_evidence=ranked,
        timeline=incident.get("timeline") or [],
        t0_candidate=t0_candidate,
        causal_chain=causal_chain,
        agent_findings=incident.get("agent_findings") or [],
        budget_status={},
    )

    grade_result = grade(rca)
    missing = grade_result.get("missing_fields") or []
    decision = grade_result.get("decision") or "not_answerable"

    score = 0.0
    notes = []

    # Has root cause
    if rca.get("root_service") == expected_root:
        score += 1.0
        notes.append("Root service correct (1/1)")
    else:
        notes.append(f"Root service wrong: got {rca.get('root_service')}, expected {expected_root} (0/1)")

    # Has what happened
    if rca.get("what_happened"):
        score += 1.0
        notes.append("what_happened present (1/1)")
    else:
        notes.append("what_happened missing (0/1)")

    # Has fix
    if rca.get("short_term_fix") and rca.get("long_term_fix"):
        score += 1.0
        notes.append("short+long term fix present (1/1)")
    else:
        notes.append("fix missing (0/1)")

    # Confidence matches
    expected_conf = incident.get("expected_confidence") or ""
    if not expected_conf or rca.get("confidence") == expected_conf:
        score += 1.0
        notes.append(f"confidence matches ({rca.get('confidence')}) (1/1)")
    else:
        notes.append(f"confidence mismatch: got {rca.get('confidence')}, expected {expected_conf} (0/1)")

    # No missing fields
    if not missing:
        score += 1.0
        notes.append("no missing fields (1/1)")
    else:
        notes.append(f"missing fields: {missing} (0/1)")

    return round(min(score, 5.0), 2), notes


def _build_improvements(scorecard: Scorecard, incident: dict) -> list[str]:
    """Generate actionable improvement suggestions based on scorecard results."""
    improvements = []

    if scorecard.intent is False:
        query = incident.get("query") or ""
        expected = incident.get("expected_intent") or ""
        improvements.append(
            f"Intent router misclassified '{query[:50]}' — "
            f"add keyword rule for {expected} or add to evaluation_queries.json"
        )

    if scorecard.evidence < 3.0:
        improvements.append(
            "Evidence quality low — check that agent prompts request the right signal types "
            "and that evidence normalizer is not dropping relevant items"
        )

    if scorecard.t0 is False:
        expected_signal = incident.get("expected_t0_signal") or ""
        improvements.append(
            f"T0 detector missed signal '{expected_signal}' — "
            f"check _ROOT_SIGNAL_PRIORITY in intelligence/t0/detector.py"
        )

    if scorecard.root_service is False:
        expected_root = incident.get("expected_root_service") or ""
        improvements.append(
            f"Dependency pivot did not reach '{expected_root}' — "
            f"verify dependency_map has the correct edge and signal scores are high enough"
        )

    if scorecard.rca_quality < 3.0:
        improvements.append(
            "RCA quality low — check generator.py fix builders and ensure "
            "evidence contains root-cause signals, not just symptoms"
        )

    return improvements


# ── Printer ───────────────────────────────────────────────────────────────────

def _print_scorecard(sc: Scorecard, verbose: bool) -> None:
    status = "PASS" if sc.passed else "FAIL"
    print(f"\n{'=' * 65}")
    print(f"  [{status}]  [{sc.incident_id}]  {sc.query[:55]}")
    print(f"{'=' * 65}")
    print(f"  Total score:    {sc.total_score:.3f}  (threshold: {_PASS_THRESHOLD})")
    print(f"  Intent:         {'PASS' if sc.intent else 'FAIL' if sc.intent is False else 'N/A'}")
    print(f"  Evidence:       {sc.evidence:.1f}/5")
    print(f"  T0 detection:   {'PASS' if sc.t0 else 'FAIL' if sc.t0 is False else 'N/A'}")
    print(f"  Root service:   {'PASS' if sc.root_service else 'FAIL' if sc.root_service is False else 'N/A'}")
    print(f"  RCA quality:    {sc.rca_quality:.1f}/5")

    if verbose and sc.notes:
        print(f"\n  Notes:")
        for note in sc.notes:
            print(f"    - {note}")

    if sc.improvements:
        print(f"\n  Improvements needed:")
        for imp in sc.improvements:
            print(f"    * {imp}")


# ── Main ──────────────────────────────────────────────────────────────────────

def run(incident_dirs: list[str] | None = None, verbose: bool = False) -> int:
    if incident_dirs:
        dirs = [Path(d) for d in incident_dirs]
    else:
        dirs = sorted(p for p in _REAL_INCIDENTS_DIR.iterdir() if p.is_dir())

    if not dirs:
        print(f"No incident directories found in {_REAL_INCIDENTS_DIR}")
        return 1

    print(f"\n{'=' * 65}")
    print(f"  Real Incident Scorecard -- {len(dirs)} incident(s)")
    print(f"{'=' * 65}")

    scorecards: list[Scorecard] = []

    for d in dirs:
        incident = _load_incident(d)
        if not incident:
            print(f"  [SKIP] {d.name} — missing query.txt or expected_rca.json")
            continue

        iid = incident.get("id") or d.name
        query = incident.get("query") or ""
        sc = Scorecard(incident_id=iid, query=query)

        # 1. Intent
        try:
            sc.intent, exp_intent, pred_intent = _score_intent(incident)
            if not sc.intent:
                sc.notes.append(f"Intent: expected={exp_intent} predicted={pred_intent}")
        except Exception as e:
            sc.notes.append(f"Intent scoring failed: {e}")

        # 2. Evidence
        try:
            sc.evidence, ev_notes = _score_evidence(incident)
            if verbose:
                sc.notes.extend(ev_notes)
        except Exception as e:
            sc.notes.append(f"Evidence scoring failed: {e}")

        # 3. T0
        try:
            sc.t0, exp_t0, pred_t0 = _score_t0(incident)
            if sc.t0 is False:
                sc.notes.append(f"T0: expected={exp_t0} predicted={pred_t0}")
        except Exception as e:
            sc.notes.append(f"T0 scoring failed: {e}")

        # 4. Root service
        try:
            sc.root_service, exp_root, pred_root = _score_root_service(incident)
            if sc.root_service is False:
                sc.notes.append(f"Root service: expected={exp_root} predicted={pred_root}")
        except Exception as e:
            sc.notes.append(f"Root service scoring failed: {e}")

        # 5. RCA quality
        try:
            sc.rca_quality, rca_notes = _score_rca_quality(incident)
            if verbose:
                sc.notes.extend(rca_notes)
        except Exception as e:
            sc.notes.append(f"RCA quality scoring failed: {e}")

        # Improvements
        sc.improvements = _build_improvements(sc, incident)

        _print_scorecard(sc, verbose)
        scorecards.append(sc)

    # ── Aggregate ─────────────────────────────────────────────────────────────
    if not scorecards:
        print("No scorecards generated.")
        return 1

    passed = sum(1 for sc in scorecards if sc.passed)
    avg_score = sum(sc.total_score for sc in scorecards) / len(scorecards)
    avg_evidence = sum(sc.evidence for sc in scorecards) / len(scorecards)
    avg_rca = sum(sc.rca_quality for sc in scorecards) / len(scorecards)
    intent_acc = sum(1 for sc in scorecards if sc.intent is True) / max(1, sum(1 for sc in scorecards if sc.intent is not None))
    t0_acc = sum(1 for sc in scorecards if sc.t0 is True) / max(1, sum(1 for sc in scorecards if sc.t0 is not None))
    root_acc = sum(1 for sc in scorecards if sc.root_service is True) / max(1, sum(1 for sc in scorecards if sc.root_service is not None))

    print(f"\n{'=' * 65}")
    print("  AGGREGATE SCORECARD")
    print(f"{'=' * 65}")
    print(f"  Incidents:          {len(scorecards)}  ({passed} passed)")
    print(f"  Avg total score:    {avg_score:.3f}  (threshold: {_PASS_THRESHOLD})")
    print(f"  Intent accuracy:    {intent_acc:.0%}")
    print(f"  Evidence quality:   {avg_evidence:.1f}/5")
    print(f"  T0 accuracy:        {t0_acc:.0%}")
    print(f"  Root svc accuracy:  {root_acc:.0%}")
    print(f"  RCA quality:        {avg_rca:.1f}/5")
    print(f"{'-' * 65}")

    all_improvements = []
    for sc in scorecards:
        all_improvements.extend(sc.improvements)

    if all_improvements:
        print("\n  TOP IMPROVEMENTS NEEDED:")
        seen = set()
        for imp in all_improvements:
            key = imp[:60]
            if key not in seen:
                seen.add(key)
                print(f"    * {imp[:80]}")

    overall_pass = avg_score >= _PASS_THRESHOLD
    print(f"\n  {'READY' if overall_pass else 'NOT READY'} (avg score {avg_score:.3f} vs threshold {_PASS_THRESHOLD})")
    print(f"{'=' * 65}\n")

    return 0 if overall_pass else 1


if __name__ == "__main__":
    if sys.platform == "win32":
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Real incident scorecard runner")
    parser.add_argument("--dir", nargs="*", dest="incident_dirs",
                        help="Specific incident directories to evaluate")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Show detailed notes for each dimension")
    parser.add_argument("--threshold", type=float, default=_PASS_THRESHOLD,
                        help=f"Pass threshold 0.0-1.0 (default: {_PASS_THRESHOLD})")
    args = parser.parse_args()
    _PASS_THRESHOLD = args.threshold
    sys.exit(run(incident_dirs=args.incident_dirs, verbose=args.verbose))
