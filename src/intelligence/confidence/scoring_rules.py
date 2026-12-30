"""
Confidence Scoring Rules
=========================
Each rule is a pure function:

    rule(inputs...) -> tuple[float, str]
        float: score delta (positive = boost, negative = penalty)
        str:   human-readable reason (empty string = rule did not fire)

Rules are stateless and side-effect-free.
The engine calls all rules and sums the deltas.

Boost rules (positive delta):
  R01  K8s + GCP agree on same root service
  R02  T0 service == dependency pivot root_service
  R03  Trace shows failure path (trace signal in evidence)
  R04  Recent deployment matches failure start time
  R05  Known failure pattern matched
  R06  Multiple evidence items point to same root service
  R07  High T0 confidence
  R08  High pivot confidence
  R09  3+ agents corroborate same service

Penalty rules (negative delta):
  P01  Only one weak symptom exists
  P02  No timestamps on evidence
  P03  No dependency path found
  P04  Conflicting root services across agents
  P05  No supporting logs or metrics
  P06  Budget stopped early
  P07  Single agent only
  P08  Root service is unknown/empty
"""
from __future__ import annotations

from collections import Counter

# ── Type alias ────────────────────────────────────────────────────────────────

RuleResult = tuple[float, str]   # (delta, reason)

# ── Symptom-only signals — never count as root-cause corroboration ────────────

from src.incidents.incident_config import ROOT_CAUSE_SIGNALS, SYMPTOM_SIGNALS

_SYMPTOM_SIGNALS = SYMPTOM_SIGNALS
_ROOT_SIGNALS    = ROOT_CAUSE_SIGNALS

# ── Boost rules ───────────────────────────────────────────────────────────────

def r01_k8s_gcp_agree(agent_findings: list[dict]) -> RuleResult:
    """K8s and GCP agents both point to the same root service."""
    roots: dict[str, str] = {}
    for f in agent_findings:
        agent = (f.get("agent") or "").lower()
        rc = (f.get("suspected_root_cause") or "").strip().lower()
        if agent in ("k8s", "gcp") and rc and rc not in ("unknown", "none"):
            roots[agent] = rc
    if len(roots) == 2 and roots.get("k8s") == roots.get("gcp"):
        return 0.20, f"K8s and GCP agree on root service: {roots['k8s']}"
    return 0.0, ""


def r02_t0_matches_pivot(t0_candidate: dict, pivot_result: dict) -> RuleResult:
    """T0 service matches dependency pivot root_service."""
    t0_svc   = (t0_candidate.get("t0_service") or "").strip().lower()
    piv_svc  = (pivot_result.get("root_service") or "").strip().lower()
    if t0_svc and piv_svc and t0_svc == piv_svc:
        return 0.15, f"T0 service matches pivot root service: {t0_svc}"
    return 0.0, ""


def r03_trace_failure_path(ranked_evidence: list[dict]) -> RuleResult:
    """Trace signal present in evidence showing failure propagation path."""
    trace_items = [
        ev for ev in ranked_evidence
        if (ev.get("signal_type") or "").lower() == "trace"
        and ev.get("confidence", 0) >= 0.6
    ]
    if trace_items:
        svcs = list({ev.get("service", "") for ev in trace_items if ev.get("service")})
        return 0.10, f"Trace failure path found across: {', '.join(svcs[:3])}"
    return 0.0, ""


def r04_deployment_time_match(
    ranked_evidence: list[dict],
    t0_candidate: dict,
) -> RuleResult:
    """Recent deployment timestamp is close to T0 timestamp (within 30 min)."""
    t0_ts = t0_candidate.get("t0_timestamp") or ""
    if not t0_ts:
        return 0.0, ""

    deploy_items = [
        ev for ev in ranked_evidence
        if (ev.get("signal_type") or "").lower() in ("deployment", "config")
        and ev.get("timestamp")
    ]
    for ev in deploy_items:
        if _within_minutes(ev["timestamp"], t0_ts, 30):
            return 0.12, (
                f"Deployment at {ev['timestamp'][:19]} is within 30 min of T0 at {t0_ts[:19]}"
            )
    return 0.0, ""


def r05_known_pattern_matched(known_failure_match: dict | None) -> RuleResult:
    """A known failure pattern was matched against the evidence."""
    if not known_failure_match:
        return 0.0, ""
    name = known_failure_match.get("pattern_name") or ""
    conf = float(known_failure_match.get("confidence") or 0.0)
    if name and conf >= 0.60:
        return 0.12, f"Known failure pattern matched: {name} (confidence={conf:.2f})"
    return 0.0, ""


def r06_multi_evidence_same_root(
    ranked_evidence: list[dict],
    root_service: str,
) -> RuleResult:
    """3+ evidence items point to the same root service."""
    if not root_service:
        return 0.0, ""
    count = sum(
        1 for ev in ranked_evidence
        if ev.get("service", "").lower() == root_service.lower()
        and (ev.get("signal_type") or "").lower() not in _SYMPTOM_SIGNALS
    )
    if count >= 3:
        return 0.10, f"{count} evidence items point to root service: {root_service}"
    if count == 2:
        return 0.05, f"2 evidence items point to root service: {root_service}"
    return 0.0, ""


def r07_t0_high_confidence(t0_candidate: dict) -> RuleResult:
    """T0 detector reported high confidence."""
    conf = (t0_candidate.get("confidence") or "").lower()
    score = float(t0_candidate.get("confidence_score") or 0.0)
    if conf == "high":
        return 0.15, f"T0 confidence is high (score={score:.2f})"
    if conf == "medium":
        return 0.07, f"T0 confidence is medium (score={score:.2f})"
    return 0.0, ""


def r08_pivot_high_confidence(pivot_result: dict) -> RuleResult:
    """Dependency pivot reported high confidence and actually pivoted."""
    conf        = (pivot_result.get("confidence") or "").lower()
    pivot_count = pivot_result.get("pivot_count", 0)
    if conf == "high" and pivot_count > 0:
        root = pivot_result.get("root_service") or ""
        return 0.12, f"Pivot confidence is high, root_service={root}"
    if conf == "medium" and pivot_count > 0:
        return 0.06, "Pivot confidence is medium"
    return 0.0, ""


def r09_multi_agent_corroboration(
    agent_findings: list[dict],
    root_service: str,
) -> RuleResult:
    """3+ agents point to the same root service."""
    if not root_service:
        return 0.0, ""
    agreeing = [
        f for f in agent_findings
        if root_service.lower() in (f.get("suspected_root_cause") or "").lower()
    ]
    if len(agreeing) >= 3:
        return 0.10, f"{len(agreeing)} agents corroborate root service: {root_service}"
    return 0.0, ""


# ── Penalty rules ─────────────────────────────────────────────────────────────

def p01_only_weak_symptom(ranked_evidence: list[dict]) -> RuleResult:
    """Only one evidence item and it is a symptom signal."""
    if len(ranked_evidence) != 1:
        return 0.0, ""
    ev = ranked_evidence[0]
    sig = (ev.get("signal_type") or "").lower()
    if sig in _SYMPTOM_SIGNALS or ev.get("evidence_role") == "symptom":
        return -0.20, "Only one weak symptom evidence item — insufficient for RCA"
    return 0.0, ""


def p02_no_timestamps(ranked_evidence: list[dict]) -> RuleResult:
    """No evidence items have timestamps."""
    has_ts = any(ev.get("timestamp") for ev in ranked_evidence)
    if not has_ts and ranked_evidence:
        return -0.10, "No timestamps on evidence — cannot establish temporal ordering"
    return 0.0, ""


def p03_no_dependency_path(pivot_result: dict) -> RuleResult:
    """Dependency map was empty — no path to walk."""
    reason = pivot_result.get("reason") or ""
    if "empty" in reason.lower() or "unavailable" in reason.lower():
        return -0.08, "No dependency path available — pivot could not be performed"
    return 0.0, ""


def p04_conflicting_root_services(agent_findings: list[dict]) -> RuleResult:
    """Agents disagree on root service (2+ different non-empty root causes)."""
    roots = [
        (f.get("suspected_root_cause") or "").strip().lower()
        for f in agent_findings
    ]
    roots = [r for r in roots if r and r not in ("unknown", "none")]
    if len(roots) < 2:
        return 0.0, ""
    unique = set(roots)
    if len(unique) >= 2:
        counts = Counter(roots)
        # Only penalise if no single root cause dominates
        top_count = counts.most_common(1)[0][1]
        if top_count < 2:
            return -0.15, f"Conflicting root services across agents: {', '.join(list(unique)[:3])}"
    return 0.0, ""


def p05_no_supporting_signals(ranked_evidence: list[dict]) -> RuleResult:
    """No logs or metrics evidence — only dependency/trace signals."""
    has_log_or_metric = any(
        (ev.get("signal_type") or "").lower() in ("oom", "restart", "error_log", "deployment", "config")
        for ev in ranked_evidence
    )
    if ranked_evidence and not has_log_or_metric:
        return -0.10, "No log or metric signals — evidence is topology-only"
    return 0.0, ""


def p06_budget_stopped_early(budget_status: dict) -> RuleResult:
    """Investigation was stopped early due to budget exhaustion."""
    if budget_status.get("exhausted"):
        reason = budget_status.get("stop_reason") or "budget limit"
        return -0.12, f"Investigation stopped early: {reason}"
    return 0.0, ""


def p07_single_agent_only(agent_findings: list[dict]) -> RuleResult:
    """Only one agent contributed findings."""
    agents = {(f.get("agent") or "").lower() for f in agent_findings if f.get("agent")}
    if len(agents) == 1:
        return -0.08, f"Only one agent ran: {next(iter(agents))}"
    return 0.0, ""


def p08_unknown_root_service(root_service: str) -> RuleResult:
    """Root service is empty or unknown."""
    if not root_service or root_service.lower() in ("unknown", "none", ""):
        return -0.15, "Root service is unknown — RCA cannot be attributed"
    return 0.0, ""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _within_minutes(ts_a: str, ts_b: str, minutes: int) -> bool:
    from datetime import datetime
    try:
        a = datetime.fromisoformat(ts_a.replace("Z", "+00:00"))
        b = datetime.fromisoformat(ts_b.replace("Z", "+00:00"))
        return abs((a - b).total_seconds()) <= minutes * 60
    except Exception:
        return False
