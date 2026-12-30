"""
Investigation Replanner
========================
Re-evaluates the investigation plan after each agent result.

Real incidents change after evidence comes in:
  - Reported service looks fine → GCP trace shows downstream catalog-api failing
  - OOM found → pivot to upstream service that caused memory pressure
  - Deployment found → skip remaining agents, go straight to RCA

Input:
    original_plan           dict   (InvestigationPlan.model_dump())
    completed_steps         list[str]  (agent names already run)
    agent_findings          list[dict] (all agent findings so far)
    ranked_evidence         list[dict] (ranked evidence items)
    t0_candidate            dict   (from intelligence/t0/detector.py)
    budget_status           dict   (from graph/budget.py)
    dependency_pivot_result dict   (from intelligence/dependency/pivot.py)

Output:
    {
        "should_replan":  bool,
        "reason":         str,
        "new_steps":      list[InvestigationStep dicts],
        "steps_to_skip":  list[str],   # agent names to skip
        "stop_now":       bool,
    }

Replan rules:

STOP EARLY if:
  1. Two agents agree on same root service
  2. T0 confidence is high (>= high)
  3. Dependency pivot confidence is high + pivot happened
  4. Enough root-cause evidence (>= 3 root-cause items)

ADD NEW STEP if:
  1. Evidence points to a different service (not the reported one)
  2. Dependency pivot found a stronger candidate not yet investigated
  3. GCP trace shows a failed downstream service not in original plan
  4. Code agent found a risky deployment → add GCP step to correlate
  5. Knowledge agent found a critical upstream dependency not yet investigated

SKIP STEPS if:
  1. Budget almost exhausted (remaining_rounds <= 1)
  2. Same signal already confirmed by another agent
  3. Agent's expected_signal already found in ranked_evidence
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from src.schemas.investigation_plan import InvestigationStep

_CONF_MAP = {"high": 0.85, "medium": 0.55, "low": 0.25, "info": 0.2}


def _conf_float(value) -> float:
    """Convert confidence to float — handles both string labels and numeric values."""
    if isinstance(value, str):
        return _CONF_MAP.get(value.lower(), 0.5)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.5


# ── Thresholds ────────────────────────────────────────────────────────────────

_HIGH_CONFIDENCE = {"high"}
_MIN_ROOT_CAUSE_ITEMS = 3
_BUDGET_CRITICAL_THRESHOLD = 1   # remaining_rounds <= this → skip low-priority steps

# Signal types that count as "root cause confirmed"
_ROOT_CAUSE_SIGNALS = {"oom", "restart", "deployment", "crash", "consumer_disconnect"}

# ── Public API ────────────────────────────────────────────────────────────────

def replan(
    original_plan: dict,
    completed_steps: list[str],
    agent_findings: list[dict],
    ranked_evidence: list[dict],
    t0_candidate: dict | None = None,
    budget_status: dict | None = None,
    dependency_pivot_result: dict | None = None,
) -> dict:
    """
    Re-evaluate the investigation plan after new evidence arrives.

    Returns a replan decision dict.
    """
    t0 = t0_candidate or {}
    budget = budget_status or {}
    pivot = dependency_pivot_result or {}
    completed = set(completed_steps or [])
    plan_steps: list[dict] = original_plan.get("steps", [])
    reported_service: str = original_plan.get("reported_service", "")

    # ── 1. Check stop-early conditions ───────────────────────────────────────
    stop, stop_reason = _check_stop_early(
        t0, pivot, ranked_evidence, agent_findings, budget
    )
    if stop:
        return _decision(
            should_replan=True,
            reason=stop_reason,
            stop_now=True,
        )

    # ── 2. Determine steps to skip ───────────────────────────────────────────
    steps_to_skip = _find_steps_to_skip(
        plan_steps, completed, ranked_evidence, budget
    )

    # ── 3. Determine new steps to add ────────────────────────────────────────
    new_steps = _find_new_steps(
        plan_steps, completed, agent_findings, ranked_evidence,
        pivot, reported_service,
    )

    # ── 4. Decide if replan is needed ────────────────────────────────────────
    should_replan = bool(new_steps or steps_to_skip)
    reason = _build_reason(new_steps, steps_to_skip)

    return _decision(
        should_replan=should_replan,
        reason=reason,
        new_steps=new_steps,
        steps_to_skip=steps_to_skip,
        stop_now=False,
    )


# ── Stop-early checks ─────────────────────────────────────────────────────────

def _check_stop_early(
    t0: dict,
    pivot: dict,
    ranked_evidence: list[dict],
    agent_findings: list[dict],
    budget: dict,
) -> tuple[bool, str]:
    """Return (stop, reason). First matching condition wins."""

    # Budget exhausted
    remaining = budget.get("remaining_rounds", budget.get("max_rounds", 6))
    if budget.get("exhausted") or remaining <= 0:
        return True, "Budget exhausted — stopping investigation"

    evidence_count = len(ranked_evidence)

    # T0 confidence high + enough evidence
    if t0.get("confidence") in _HIGH_CONFIDENCE and evidence_count >= _MIN_ROOT_CAUSE_ITEMS:
        return True, (
            f"T0 confidence is high (signal={t0.get('signal_type')}, "
            f"service={t0.get('root_service')}) — sufficient to generate RCA"
        )

    # Dependency pivot confidence high + pivot happened
    if (
        pivot.get("confidence") in _HIGH_CONFIDENCE
        and pivot.get("pivot_count", 0) > 0
        and evidence_count >= _MIN_ROOT_CAUSE_ITEMS
    ):
        return True, (
            f"Dependency pivot found root service={pivot.get('root_service')} "
            f"with high confidence — stopping early"
        )

    # 2+ agents agree on same root service
    if _agents_agree(agent_findings):
        agreed = _most_common_root(agent_findings)
        return True, f"2+ agents agree on root service={agreed} — stopping early"

    # Enough root-cause evidence
    root_cause_count = sum(
        1 for ev in ranked_evidence
        if ev.get("evidence_role") == "root_cause"
        or ev.get("signal_type") in _ROOT_CAUSE_SIGNALS
    )
    if root_cause_count >= _MIN_ROOT_CAUSE_ITEMS:
        return True, (
            f"Sufficient root-cause evidence collected "
            f"({root_cause_count} root-cause items) — stopping early"
        )

    return False, ""


# ── Skip-step logic ───────────────────────────────────────────────────────────

def _find_steps_to_skip(
    plan_steps: list[dict],
    completed: set[str],
    ranked_evidence: list[dict],
    budget: dict,
) -> list[str]:
    """Return list of agent names whose steps should be skipped."""
    to_skip: list[str] = []
    remaining = budget.get("remaining_rounds", budget.get("max_rounds", 6))
    confirmed_signals = _confirmed_signal_types(ranked_evidence)

    for step in plan_steps:
        agent = step.get("agent", "")
        if agent in completed:
            continue

        # Budget critical → skip low-priority steps
        if remaining <= _BUDGET_CRITICAL_THRESHOLD and step.get("priority") in ("low", "medium"):
            to_skip.append(agent)
            continue

        # Expected signal already confirmed by another agent
        expected = step.get("expected_signal", "")
        if expected and _signal_already_confirmed(expected, confirmed_signals):
            to_skip.append(agent)

    return list(dict.fromkeys(to_skip))  # deduplicate, preserve order


def _signal_already_confirmed(expected_signal: str, confirmed: set[str]) -> bool:
    """Check if the expected signal type is already in confirmed evidence."""
    expected_lower = expected_signal.lower()
    return any(sig in expected_lower for sig in confirmed)


def _confirmed_signal_types(ranked_evidence: list[dict]) -> set[str]:
    """Extract signal types from high-confidence evidence."""
    return {
        ev.get("signal_type", "").lower()
        for ev in ranked_evidence
        if _conf_float(ev.get("confidence", 0)) >= 0.7 and ev.get("signal_type")
    }


# ── New-step logic ────────────────────────────────────────────────────────────

def _find_new_steps(
    plan_steps: list[dict],
    completed: set[str],
    agent_findings: list[dict],
    ranked_evidence: list[dict],
    pivot: dict,
    reported_service: str,
) -> list[dict]:
    """Return list of new InvestigationStep dicts to add to the plan."""
    new_steps: list[dict] = []
    planned_agents = {s.get("agent") for s in plan_steps}
    next_id = _next_step_id(plan_steps)

    # Rule 1: Evidence points to a different service not yet investigated
    alt_service = _find_alternate_service(ranked_evidence, reported_service)
    if alt_service and "gcp" not in completed:
        new_steps.append(_make_step(
            step_id=next_id,
            agent="gcp",
            reason=f"Evidence points to {alt_service} — investigate with GCP agent",
            expected_signal="error_log or latency signal",
            priority="high",
        ))
        next_id += 1

    # Rule 2: Dependency pivot found a stronger candidate not yet investigated
    pivot_service = pivot.get("root_service", "")
    if (
        pivot_service
        and pivot_service != reported_service
        and "knowledge" not in completed
        and "knowledge" not in planned_agents
    ):
        new_steps.append(_make_step(
            step_id=next_id,
            agent="knowledge",
            reason=f"Dependency pivot found {pivot_service} — check dependency context",
            expected_signal="dependency signal",
            priority="high",
        ))
        next_id += 1

    # Rule 3: GCP trace shows failed downstream service → add k8s step
    downstream = _find_downstream_failure(agent_findings)
    if downstream and "k8s" not in completed and "k8s" not in planned_agents:
        new_steps.append(_make_step(
            step_id=next_id,
            agent="k8s",
            reason=f"GCP trace shows downstream failure in {downstream} — check K8s pods",
            expected_signal="restart or error_log signal",
            priority="high",
        ))
        next_id += 1

    # Rule 4: Code agent found risky deployment → add GCP step to correlate
    if _code_found_risky_deployment(agent_findings) and "gcp" not in completed:
        new_steps.append(_make_step(
            step_id=next_id,
            agent="gcp",
            reason="Code agent found risky deployment — correlate with GCP error spike",
            expected_signal="error_log or latency spike correlated with deploy time",
            priority="high",
        ))
        next_id += 1

    # Rule 5: Knowledge found critical upstream dependency not yet investigated
    upstream = _find_uninvestigated_upstream(agent_findings, completed)
    if upstream and "gcp" not in completed:
        new_steps.append(_make_step(
            step_id=next_id,
            agent="gcp",
            reason=f"Knowledge found critical upstream dependency {upstream} — check GCP",
            expected_signal="error_log signal",
            priority="medium",
        ))
        next_id += 1

    # Deduplicate by agent (keep first occurrence)
    seen: set[str] = set()
    deduped: list[dict] = []
    for step in new_steps:
        if step["agent"] not in seen:
            seen.add(step["agent"])
            deduped.append(step)

    return deduped


# ── Evidence analysis helpers ─────────────────────────────────────────────────

def _find_alternate_service(ranked_evidence: list[dict], reported_service: str) -> str:
    """
    Return a service name from evidence that differs from the reported service
    and has high confidence. Returns empty string if none found.
    """
    for ev in ranked_evidence:
        svc = (ev.get("service") or "").strip()
        if (
            svc
            and svc != reported_service
            and _conf_float(ev.get("confidence", 0)) >= 0.75
            and ev.get("evidence_role") in ("root_cause", "contributing")
        ):
            return svc
    return ""


def _find_downstream_failure(agent_findings: list[dict]) -> str:
    """
    Return a downstream service name if GCP agent found trace failures
    pointing to a different service.
    """
    for finding in agent_findings:
        if finding.get("agent") != "gcp":
            continue
        for ev in finding.get("evidence", []):
            signal = (ev.get("signal_type") or "").lower()
            if "trace" in signal or "downstream" in signal:
                svc = ev.get("service", "")
                if svc:
                    return svc
        # Also check suspected_root_cause
        rc = finding.get("suspected_root_cause", "")
        if rc and rc != finding.get("service", ""):
            return rc
    return ""


def _code_found_risky_deployment(agent_findings: list[dict]) -> bool:
    """Return True if code agent found a deployment with high suspicion score."""
    for finding in agent_findings:
        if finding.get("agent") != "code":
            continue
        for ev in finding.get("evidence", []):
            signal = (ev.get("signal_type") or "").lower()
            if signal == "deployment" and _conf_float(ev.get("confidence", 0)) >= 0.75:
                return True
        # Check summary for deployment language
        summary = (finding.get("summary") or "").lower()
        if "deployment" in summary and _conf_float(finding.get("confidence", 0)) >= 0.7:
            return True
    return False


def _find_uninvestigated_upstream(
    agent_findings: list[dict],
    completed: set[str],
) -> str:
    """
    Return an upstream service name from knowledge findings that hasn't
    been investigated yet.
    """
    for finding in agent_findings:
        if finding.get("agent") != "knowledge":
            continue
        for ev in finding.get("evidence", []):
            signal = (ev.get("signal_type") or "").lower()
            if "dependency" in signal or "upstream" in signal:
                svc = ev.get("service", "")
                if svc and svc not in completed:
                    return svc
    return ""


# ── Agent agreement helpers ───────────────────────────────────────────────────

def _agents_agree(agent_findings: list[dict]) -> bool:
    """Return True if 2+ agents have the same suspected_root_cause."""
    root_causes = [
        (f.get("suspected_root_cause") or "").strip().lower()
        for f in agent_findings
    ]
    root_causes = [rc for rc in root_causes if rc and rc not in ("unknown", "none", "")]
    if len(root_causes) < 2:
        return False
    counts = Counter(root_causes)
    return any(count >= 2 for count in counts.values())


def _most_common_root(agent_findings: list[dict]) -> str:
    """Return the most common suspected_root_cause across agent findings."""
    root_causes = [
        (f.get("suspected_root_cause") or "").strip().lower()
        for f in agent_findings
    ]
    root_causes = [rc for rc in root_causes if rc and rc not in ("unknown", "none", "")]
    if not root_causes:
        return ""
    return Counter(root_causes).most_common(1)[0][0]


# ── Utility helpers ───────────────────────────────────────────────────────────

def _next_step_id(plan_steps: list[dict]) -> int:
    """Return the next available step_id (max existing + 1, or 100 for new steps)."""
    if not plan_steps:
        return 100
    return max(s.get("step_id", 0) for s in plan_steps) + 1


def _make_step(
    step_id: int,
    agent: str,
    reason: str,
    expected_signal: str,
    priority: str,
) -> dict:
    """Build an InvestigationStep dict."""
    return InvestigationStep(
        step_id=step_id,
        agent=agent,
        reason=reason,
        expected_signal=expected_signal,
        priority=priority,
    ).model_dump()


def _build_reason(new_steps: list[dict], steps_to_skip: list[str]) -> str:
    parts: list[str] = []
    if new_steps:
        agents = [s["agent"] for s in new_steps]
        parts.append(f"Adding steps for: {', '.join(agents)}")
    if steps_to_skip:
        parts.append(f"Skipping: {', '.join(steps_to_skip)}")
    return "; ".join(parts) if parts else "No changes needed"


def _decision(
    should_replan: bool,
    reason: str,
    new_steps: list[dict] | None = None,
    steps_to_skip: list[str] | None = None,
    stop_now: bool = False,
) -> dict:
    return {
        "should_replan": should_replan,
        "reason": reason,
        "new_steps": new_steps or [],
        "steps_to_skip": steps_to_skip or [],
        "stop_now": stop_now,
    }
