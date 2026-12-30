"""
Review Board Node
==================
Runs after: dependency_pivot
Runs before: budget_check

Runs the Evidence Review Board to:
  1. Score agent agreement on root service
  2. Detect contradictions between agents/evidence
  3. Validate evidence supports the claimed root cause
  4. Compute confidence adjustment
  5. Gate high confidence when conditions are not met

State reads:
    k8s_findings, gcp_findings, code_findings, knowledge_findings
    ranked_evidence
    t0_candidate
    dependency_pivot_result
    confidence_result

State writes:
    review_board_result   dict   — full ReviewBoardResult
    confidence_result     dict   — updated with adjustment applied
"""
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.agents.review_board.consensus import run_review_board
from src.intelligence.confidence.confidence_engine import level_from_score
from src.core.node_events import node_started, node_completed
from src.core.event_stream import Stage

logger = get_logger()

_EMPTY_RESULT = {
    "consensus_root_service":      "",
    "agreement_score":             0.0,
    "contradictions":              [],
    "missing_evidence":            [],
    "final_confidence_adjustment": 0.0,
    "high_confidence_blocked":     False,
    "block_reason":                "",
    "board_summary":               "Review board not run.",
}


@safe_node("review_board", fallback={"review_board_result": _EMPTY_RESULT})
def review_board_node(state: IncidentState) -> dict:
    run_id = state.get("run_id") or ""
    node_started(run_id, Stage.REVIEW_BOARD, "Running evidence review board")
    agent_findings = [
        f for f in [
            state.get("k8s_findings"),
            state.get("gcp_findings"),
            state.get("code_findings"),
            state.get("knowledge_findings"),
        ]
        if f and isinstance(f, dict)
    ]

    ranked_evidence = state.get("ranked_evidence") or []
    t0_candidate    = state.get("t0_candidate") or {}
    pivot_result    = state.get("dependency_pivot_result") or {}
    conf_result     = state.get("confidence_result") or {}

    board = run_review_board(
        agent_findings=agent_findings,
        ranked_evidence=ranked_evidence,
        t0_candidate=t0_candidate,
        dependency_pivot_result=pivot_result,
        confidence_result=conf_result,
    )

    logger.info(
        f"[review_board] consensus={board['consensus_root_service']!r} "
        f"agreement={board['agreement_score']:.0%} "
        f"contradictions={len(board['contradictions'])} "
        f"missing={len(board['missing_evidence'])} "
        f"adjustment={board['final_confidence_adjustment']:+.3f} "
        f"blocked={board['high_confidence_blocked']}"
    )

    node_completed(
        run_id, Stage.REVIEW_BOARD,
        board.get("board_summary") or "Review board complete",
        metadata={
            "agreement_score":   board["agreement_score"],
            "contradictions":    len(board["contradictions"]),
            "blocked":           board["high_confidence_blocked"],
            "adjustment":        board["final_confidence_adjustment"],
        },
    )

    # Apply adjustment to confidence_result
    updated_conf = _apply_adjustment(conf_result, board)

    return {
        "review_board_result": board,
        "confidence_result":   updated_conf,
    }


def _apply_adjustment(conf_result: dict, board: dict) -> dict:
    """
    Apply the review board's confidence adjustment to the existing
    confidence_result dict.

    If high confidence is blocked, cap the level at "medium".
    """
    if not conf_result:
        return conf_result

    adjustment = board.get("final_confidence_adjustment", 0.0)
    blocked     = board.get("high_confidence_blocked", False)

    current_score = float(conf_result.get("score") or 0.0)
    new_score     = round(max(0.0, min(1.0, current_score + adjustment)), 4)
    new_level     = level_from_score(new_score)

    # Cap at medium if high confidence is blocked
    if blocked and new_level == "high":
        new_level = "medium"

    updated = dict(conf_result)
    updated["score"] = new_score
    updated["level"] = new_level

    # Record the adjustment in penalties/reasons
    if adjustment < 0:
        penalties = list(updated.get("penalties") or [])
        penalties.append(
            f"Review board adjustment: {adjustment:+.3f} "
            f"({len(board.get('contradictions', []))} contradiction(s))"
        )
        updated["penalties"] = penalties
    elif adjustment > 0:
        reasons = list(updated.get("reasons") or [])
        reasons.append(
            f"Review board consensus bonus: {adjustment:+.3f} "
            f"(agreement {board.get('agreement_score', 0):.0%})"
        )
        updated["reasons"] = reasons

    if blocked:
        penalties = list(updated.get("penalties") or [])
        penalties.append(f"High confidence blocked: {board.get('block_reason', '')[:80]}")
        updated["penalties"] = penalties

    return updated
