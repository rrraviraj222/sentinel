"""
Investigation Budget
=====================
Canonical constants, state schema, and pure check functions.

All budget logic lives here. Nodes and routers import from this module.

Limits (from TODO spec):
    MAX_AGENT_CALLS          = 4
    MAX_TOOL_CALLS_PER_AGENT = 5
    MAX_DEPENDENCY_PIVOTS    = 3
    MAX_RAW_LOG_LINES        = 200
    MAX_EVIDENCE_ITEMS       = 50
    MAX_GRAPH_ROUNDS         = 6

Early-stop conditions:
    - 2+ agents agree on same root service
    - T0 confidence is high
    - dependency pivot confidence is high
    - RCA has enough evidence (evidence_items >= MIN_EVIDENCE_FOR_STOP)
    - budget is exhausted
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional

# ── Limits ────────────────────────────────────────────────────────────────────

MAX_AGENT_CALLS          = 4
MAX_TOOL_CALLS_PER_AGENT = 5
MAX_DEPENDENCY_PIVOTS    = 3
MAX_RAW_LOG_LINES        = 200
MAX_EVIDENCE_ITEMS       = 50
MAX_GRAPH_ROUNDS         = 6

# Minimum evidence items before early stop is allowed
MIN_EVIDENCE_FOR_STOP = 3

# Confidence thresholds for early stop
_HIGH_CONFIDENCE_LABELS = {"high"}
_MEDIUM_OR_ABOVE = {"medium", "high"}


# ── Budget state ──────────────────────────────────────────────────────────────

@dataclass
class BudgetState:
    """Tracks all budget counters for one investigation run."""
    agent_calls:        int                  = 0
    tool_calls:         dict[str, int]       = field(default_factory=dict)
    dependency_pivots:  int                  = 0
    graph_rounds:       int                  = 0
    stop_reason:        Optional[str]        = None

    # Legacy fields kept for backward compat with existing nodes
    max_rounds:         int                  = MAX_GRAPH_ROUNDS
    current_round:      int                  = 0
    remaining_rounds:   int                  = MAX_GRAPH_ROUNDS
    exhausted:          bool                 = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "BudgetState":
        return cls(
            agent_calls=d.get("agent_calls", 0),
            tool_calls=d.get("tool_calls", {}),
            dependency_pivots=d.get("dependency_pivots", 0),
            graph_rounds=d.get("graph_rounds", d.get("current_round", 0)),
            stop_reason=d.get("stop_reason"),
            max_rounds=d.get("max_rounds", MAX_GRAPH_ROUNDS),
            current_round=d.get("current_round", 0),
            remaining_rounds=d.get("remaining_rounds", MAX_GRAPH_ROUNDS),
            exhausted=d.get("exhausted", False),
        )


# ── Pure check functions ──────────────────────────────────────────────────────

def is_exhausted(budget: dict) -> tuple[bool, str]:
    """
    Check if any hard limit has been reached.

    Returns (exhausted: bool, reason: str).
    """
    agent_calls = budget.get("agent_calls", 0)
    graph_rounds = budget.get("graph_rounds", budget.get("current_round", 0))
    dep_pivots = budget.get("dependency_pivots", 0)

    if graph_rounds >= MAX_GRAPH_ROUNDS:
        return True, f"max graph rounds reached ({graph_rounds}/{MAX_GRAPH_ROUNDS})"
    if agent_calls >= MAX_AGENT_CALLS:
        return True, f"max agent calls reached ({agent_calls}/{MAX_AGENT_CALLS})"
    if dep_pivots >= MAX_DEPENDENCY_PIVOTS:
        return True, f"max dependency pivots reached ({dep_pivots}/{MAX_DEPENDENCY_PIVOTS})"
    if budget.get("exhausted"):
        return True, budget.get("stop_reason") or "budget exhausted"

    return False, ""


def should_stop_early(
    budget: dict,
    t0_candidate: dict,
    dependency_pivot_result: dict,
    ranked_evidence: list[dict],
    agent_findings: list[dict],
) -> tuple[bool, str]:
    """
    Check if investigation should stop early due to high confidence.

    Returns (stop: bool, reason: str).

    Stop conditions:
    1. Budget exhausted (hard limit)
    2. T0 confidence is high
    3. Dependency pivot confidence is high
    4. 2+ agents agree on same root service
    5. Enough evidence collected (>= MIN_EVIDENCE_FOR_STOP root-cause items)
    """
    # 1. Hard limit
    exhausted, reason = is_exhausted(budget)
    if exhausted:
        return True, reason

    evidence_count = len(ranked_evidence)

    # 2. T0 confidence high + enough evidence
    t0_conf = (t0_candidate or {}).get("confidence", "low")
    if t0_conf in _HIGH_CONFIDENCE_LABELS and evidence_count >= MIN_EVIDENCE_FOR_STOP:
        return True, f"T0 confidence is high ({t0_conf}) with {evidence_count} evidence items"

    # 3. Dependency pivot confidence high + pivot actually happened
    pivot_result = dependency_pivot_result or {}
    pivot_conf = pivot_result.get("confidence", "low")
    pivot_count = pivot_result.get("pivot_count", 0)
    if pivot_conf in _HIGH_CONFIDENCE_LABELS and pivot_count > 0 and evidence_count >= MIN_EVIDENCE_FOR_STOP:
        return True, (
            f"Dependency pivot confidence is high ({pivot_conf}), "
            f"root_service={pivot_result.get('root_service')}"
        )

    # 4. 2+ agents agree on same root service
    if _agents_agree(agent_findings, ranked_evidence):
        return True, "2+ agents agree on the same root service"

    # 5. Enough root-cause evidence collected
    root_cause_count = sum(
        1 for ev in ranked_evidence
        if ev.get("evidence_role") == "root_cause"
    )
    if root_cause_count >= MIN_EVIDENCE_FOR_STOP and evidence_count >= MIN_EVIDENCE_FOR_STOP * 2:
        return True, (
            f"Sufficient root-cause evidence collected "
            f"({root_cause_count} root-cause items, {evidence_count} total)"
        )

    return False, ""


def increment_agent_calls(budget: dict, agent: str) -> dict:
    """Return updated budget dict with agent_calls incremented."""
    updated = dict(budget)
    updated["agent_calls"] = budget.get("agent_calls", 0) + 1
    tool_calls = dict(budget.get("tool_calls") or {})
    tool_calls[agent] = tool_calls.get(agent, 0)
    updated["tool_calls"] = tool_calls
    updated["graph_rounds"] = budget.get("graph_rounds", budget.get("current_round", 0)) + 1
    updated["current_round"] = updated["graph_rounds"]
    updated["remaining_rounds"] = max(0, MAX_GRAPH_ROUNDS - updated["graph_rounds"])
    updated["exhausted"] = updated["graph_rounds"] >= MAX_GRAPH_ROUNDS or updated["agent_calls"] >= MAX_AGENT_CALLS
    return updated


def build_exhausted_budget(reason: str, budget: dict) -> dict:
    """Return a budget dict marked as exhausted with a stop reason."""
    updated = dict(budget)
    updated["exhausted"] = True
    updated["stop_reason"] = reason
    updated["remaining_rounds"] = 0
    return updated


def exhausted_message(stop_reason: str) -> str:
    """Standard message to append to RCA when budget was exhausted."""
    return (
        f"\n\n> ⚠️ **Investigation stopped**: {stop_reason}. "
        "Current RCA is based on available evidence."
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _agents_agree(agent_findings: list[dict], ranked_evidence: list[dict]) -> bool:
    """
    Return True if 2+ agents have the same suspected_root_cause service.
    """
    if not agent_findings:
        return False

    # Collect suspected_root_cause from each agent finding
    root_causes: list[str] = []
    for finding in agent_findings:
        rc = (finding.get("suspected_root_cause") or "").strip().lower()
        if rc and rc not in ("unknown", "none", ""):
            root_causes.append(rc)

    if len(root_causes) < 2:
        return False

    # Check if any root cause appears 2+ times
    from collections import Counter
    counts = Counter(root_causes)
    return any(count >= 2 for count in counts.values())
