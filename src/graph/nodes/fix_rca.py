import json
import time
from src.state.incident_state import IncidentState
from src.core.llm import get_chat_llm, invoke_chain_with_retry
from src.graph.intelligence.evidence_compressor import compress_evidence_for_llm
from src.prompts.rca import RCA_PROMPT
from src.schemas.rca import RCAReport
from src.core.execution_events import emit_event

MAX_FIX_ATTEMPTS = 1


def fix_rca_node(state: IncidentState) -> dict:
    _start = time.perf_counter()

    attempts = state.get("fix_rca_attempts", 0) + 1
    emit_event("fix_rca", "running", reason=f"Fix RCA (attempt {attempts})")

    if attempts > MAX_FIX_ATTEMPTS:
        emit_event("fix_rca", "completed", duration_ms=(time.perf_counter() - _start) * 1000,
                  summary="max attempts reached, forcing valid")
        return {
            "fix_rca_attempts": attempts,
            "rca_validation": {
                "valid": True,
                "forced_valid": True,
                "reason": "Max RCA fix attempts reached. Proceeding to grader.",
            },
        }

    validation = state.get("rca_validation") or {}

    llm = get_chat_llm()
    chain = RCA_PROMPT | llm.with_structured_output(RCAReport)

    # Priority compression before LLM call
    compression = compress_evidence_for_llm(state, max_chars=6000)
    compressed = compression["compressed_data"] if compression["kept_count"] > 0 else {}
    compressed_ranked = compressed.get("ranked_evidence", state.get("ranked_evidence", []))

    from src.core.llm import invoke_chain_with_retry
    
    rca = invoke_chain_with_retry(chain, {
        "parsed_input": state.get("parsed_input", {}),
        "ranked_evidence": compressed_ranked,
        "fused_evidence": state.get("fused_evidence", []),
        "blast_radius": state.get("blast_radius", {}),
        "knowledge_findings": state.get("knowledge_findings", {}),
        "probable_root_cause": json.dumps(
            {
                "current_rca": state.get("rca_report", {}),
                "validation_errors": validation,
                "instruction": (
                    "Fix the RCA report. Remove unsupported recommendations. "
                    "Only use existing evidence_ids. Do not invent evidence IDs. "
                    "If evidence is insufficient, keep the RCA conservative."
                ),
            },
            default=str,
        ),
    })

    rca_dict = rca.model_dump()

    # Preserve confidence metadata from draft_rca_node
    prev = state.get("rca_report") or {}
    for key in ("confidence_label", "weighted_confidence_score", "confidence_breakdown", "observability_penalties"):
        if key in prev and key not in rca_dict:
            rca_dict[key] = prev[key]

    from src.contracts.rca_contract import repair_rca_report
    rca_dict = repair_rca_report(rca_dict, state)

    _dur = (time.perf_counter() - _start) * 1000
    emit_event("fix_rca", "completed", duration_ms=_dur, summary=f"attempt {attempts}")

    return {
        "rca_report": rca_dict,
        "fix_rca_attempts": attempts,
    }
