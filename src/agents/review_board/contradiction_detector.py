"""
Contradiction Detector
=======================
Detects disagreements between agents and conflicts within evidence
that should reduce confidence in the RCA.

Contradiction types:
  1. Agent root-service conflict — agents point to different services
     with no dominant consensus.
  2. Signal conflict — one agent says OOM, another says deployment,
     with no corroboration.
  3. Timeline conflict — evidence timestamps contradict the causal chain
     (symptom appears before claimed root cause).
  4. Service conflict — T0 service differs from pivot root_service
     with no explanation.
  5. Evidence-claim conflict — root cause claims X but evidence shows Y.

Output:
    list[Contradiction]  — each item describes one detected conflict.

Each Contradiction:
{
    "type":        str,   # "agent_conflict" | "signal_conflict" | ...
    "description": str,
    "agents":      list[str],   # agents involved
    "severity":    str,   # "major" | "minor"
    "confidence_penalty": float,  # suggested penalty (0.0 – 0.20)
}
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, asdict


@dataclass
class Contradiction:
    type:               str
    description:        str
    agents:             list[str]  = field(default_factory=list)
    severity:           str        = "minor"   # "major" | "minor"
    confidence_penalty: float      = 0.05

    def to_dict(self) -> dict:
        return asdict(self)


def detect(
    agent_findings: list[dict],
    ranked_evidence: list[dict],
    t0_candidate: dict,
    dependency_pivot_result: dict,
) -> list[dict]:
    """
    Detect contradictions across agent findings and evidence.

    Returns list of Contradiction dicts (empty = no contradictions).
    """
    contradictions: list[Contradiction] = []
    t0 = t0_candidate or {}
    pivot = dependency_pivot_result or {}

    # 1. Agent root-service conflict
    c = _detect_agent_conflict(agent_findings)
    if c:
        contradictions.append(c)

    # 2. Signal conflict (agents report incompatible root signals)
    c = _detect_signal_conflict(agent_findings)
    if c:
        contradictions.append(c)

    # 3. T0 vs pivot service conflict
    c = _detect_t0_pivot_conflict(t0, pivot)
    if c:
        contradictions.append(c)

    # 4. Timeline conflict (symptom before root cause)
    c = _detect_timeline_conflict(ranked_evidence, t0)
    if c:
        contradictions.append(c)

    # 5. Evidence-claim conflict (no evidence for claimed signal)
    c = _detect_evidence_claim_conflict(agent_findings, ranked_evidence)
    if c:
        contradictions.append(c)

    return [c.to_dict() for c in contradictions]


# ── Detectors ─────────────────────────────────────────────────────────────────

def _detect_agent_conflict(agent_findings: list[dict]) -> Contradiction | None:
    """
    Agents point to different root services with no dominant consensus.
    Fires when 2+ distinct root services each appear exactly once.
    """
    roots = [
        (f.get("suspected_root_cause") or "").strip().lower()
        for f in agent_findings
    ]
    roots = [r for r in roots if r and r not in ("unknown", "none", "")]
    if len(roots) < 2:
        return None

    counts = Counter(roots)
    top_count = counts.most_common(1)[0][1]
    unique = set(roots)

    # Conflict: 2+ distinct services, none dominates (top count < 2)
    if len(unique) >= 2 and top_count < 2:
        agents_involved = [
            (f.get("agent") or "unknown")
            for f in agent_findings
            if (f.get("suspected_root_cause") or "").strip().lower() in unique
        ]
        return Contradiction(
            type="agent_conflict",
            description=(
                f"Agents disagree on root service: "
                f"{', '.join(f'{svc} (x{cnt})' for svc, cnt in counts.most_common(3))}"
            ),
            agents=list(dict.fromkeys(agents_involved)),
            severity="major",
            confidence_penalty=0.15,
        )
    return None


def _detect_signal_conflict(agent_findings: list[dict]) -> Contradiction | None:
    """
    Agents report incompatible root-cause signal types with no overlap.
    E.g. K8s says OOM, Code says no changes, GCP says deployment.
    """
    # Collect (agent, signal) pairs from evidence
    agent_signals: dict[str, set[str]] = {}
    for finding in agent_findings:
        agent = (finding.get("agent") or "").lower()
        if not agent:
            continue
        for ev in (finding.get("evidence") or []):
            sig = (ev.get("signal_type") or ev.get("signal") or "").lower()
            if sig and sig not in ("unknown", "error_log", ""):
                agent_signals.setdefault(agent, set()).add(sig)

    if len(agent_signals) < 2:
        return None

    # Root-cause signal groups (incompatible with each other)
    _INCOMPATIBLE = [
        {"oom", "restart"},
        {"deployment", "config"},
        {"latency", "trace"},
    ]

    agents_list = list(agent_signals.items())
    for i in range(len(agents_list)):
        for j in range(i + 1, len(agents_list)):
            agent_a, sigs_a = agents_list[i]
            agent_b, sigs_b = agents_list[j]
            # Check if they belong to different incompatible groups
            group_a = next((g for g in _INCOMPATIBLE if sigs_a & g), None)
            group_b = next((g for g in _INCOMPATIBLE if sigs_b & g), None)
            if group_a and group_b and group_a != group_b:
                return Contradiction(
                    type="signal_conflict",
                    description=(
                        f"{agent_a} signals {sigs_a & group_a} conflict with "
                        f"{agent_b} signals {sigs_b & group_b}"
                    ),
                    agents=[agent_a, agent_b],
                    severity="minor",
                    confidence_penalty=0.08,
                )
    return None


def _detect_t0_pivot_conflict(t0: dict, pivot: dict) -> Contradiction | None:
    """
    T0 service and pivot root_service differ significantly.
    Only fires when both are set and clearly different (not substring match).
    """
    t0_svc   = (t0.get("t0_service") or "").strip().lower()
    piv_svc  = (pivot.get("root_service") or "").strip().lower()

    if not t0_svc or not piv_svc:
        return None
    if t0_svc == piv_svc:
        return None
    # Allow substring match (e.g. "catalog-api" vs "catalog-api-v2")
    if t0_svc in piv_svc or piv_svc in t0_svc:
        return None

    return Contradiction(
        type="t0_pivot_conflict",
        description=(
            f"T0 detector identified {t0_svc!r} but dependency pivot "
            f"found {piv_svc!r} as root service"
        ),
        agents=["t0_detector", "dependency_pivot"],
        severity="minor",
        confidence_penalty=0.08,
    )


def _detect_timeline_conflict(
    ranked_evidence: list[dict],
    t0: dict,
) -> Contradiction | None:
    """
    A symptom-only signal appears before the claimed T0 timestamp.
    This suggests the T0 detection may be wrong.
    """
    t0_ts = t0.get("t0_timestamp") or ""
    if not t0_ts:
        return None

    _SYMPTOM_SIGNALS = {"error_log", "latency", "trace"}
    _ROOT_SIGNALS    = {"oom", "restart", "deployment", "config"}

    # Find earliest root-cause signal timestamp
    root_ts = None
    for ev in ranked_evidence:
        sig = (ev.get("signal_type") or "").lower()
        ts  = ev.get("timestamp") or ""
        if sig in _ROOT_SIGNALS and ts:
            if root_ts is None or ts < root_ts:
                root_ts = ts

    if not root_ts:
        return None

    # Find any symptom that appears before the root signal
    for ev in ranked_evidence:
        sig = (ev.get("signal_type") or "").lower()
        ts  = ev.get("timestamp") or ""
        if sig in _SYMPTOM_SIGNALS and ts and ts < root_ts:
            return Contradiction(
                type="timeline_conflict",
                description=(
                    f"Symptom signal {sig!r} at {ts[:19]} appears before "
                    f"root-cause signal at {root_ts[:19]} — timeline may be incorrect"
                ),
                agents=[],
                severity="minor",
                confidence_penalty=0.05,
            )
    return None


def _detect_evidence_claim_conflict(
    agent_findings: list[dict],
    ranked_evidence: list[dict],
) -> Contradiction | None:
    """
    An agent claims a root cause but has zero supporting evidence items.
    """
    evidence_signals = {
        (ev.get("signal_type") or "").lower()
        for ev in ranked_evidence
        if ev.get("signal_type")
    } - {""}

    for finding in agent_findings:
        agent = finding.get("agent") or "unknown"
        rc = (finding.get("suspected_root_cause") or "").lower()
        if not rc or rc in ("unknown", "none"):
            continue

        # Check if the agent has any evidence items
        agent_evidence = finding.get("evidence") or []
        if not agent_evidence and rc:
            return Contradiction(
                type="evidence_claim_conflict",
                description=(
                    f"{agent} claims root cause {rc!r} but provided no supporting evidence"
                ),
                agents=[agent],
                severity="minor",
                confidence_penalty=0.05,
            )
    return None
