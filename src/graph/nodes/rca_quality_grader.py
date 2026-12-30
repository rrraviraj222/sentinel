from src.core.llm import get_chat_llm, invoke_chain_with_retry

from src.prompts.graders.rca_grader import RCA_GRADER_PROMPT
from src.schemas.grader import RCAQualityGrade
from src.state.incident_state import IncidentState

def rca_quality_grader_node(state: IncidentState) -> dict:
    llm = get_chat_llm()
    chain = RCA_GRADER_PROMPT | llm.with_structured_output(RCAQualityGrade)

    result = invoke_chain_with_retry(chain, {
        "rca_report": state.get("rca_report", {}),
        "ranked_evidence": state.get("ranked_evidence", []),
        "fused_evidence": state.get("fused_evidence", []),
       })

    result_dict = result.model_dump()

    # Trace hook
    try:
        from src.observability.trace_hooks import trace_rca_quality
        trace_state = dict(state)
        trace_state["rca_grade"] = result_dict
        trace_state["rca_quality_score"] = result_dict.get("score", 0)
        trace_rca_quality(trace_state)
    except Exception:
        pass

    return {
        "rca_grade": result_dict
    }
