from langchain_core.prompts import ChatPromptTemplate


RCA_GRADER_PROMPT = ChatPromptTemplate.from_messages([
("system", """
You are an RCA quality grader.

Evaluate:
- evidence sufficiency
- root cause grounding
- hallucination risk
- confidence quality

Rules:
- If evidence is weak → needs_more_evidence
- If RCA is speculative → low_confidence
- If impossible to determine → not_answerable
- Otherwise → sufficient
"""),
("human", """
RCA Report:
{rca_report}

Ranked Evidence:
{ranked_evidence}

Fused Evidence:
{fused_evidence}
"""),
])