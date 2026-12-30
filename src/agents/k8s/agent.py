from src.core.llm import get_chat_llm
from src.agents.k8s.prompts.k8s import K8S_PROMPT
from src.schemas.agent_finding import AgentFinding


def synthesize_k8s_finding(
        task: str,
        context: str = "",
        tool_evidence: str = "",
) -> AgentFinding:
    llm = get_chat_llm()
    chain = K8S_PROMPT | llm.with_structured_output(AgentFinding)
    result: AgentFinding = chain.invoke({
        "task": task,
        "context": context,
        "tool_evidence": tool_evidence,
    })
    # Ensure agent field is always set correctly
    return result.model_copy(update={"agent": "k8s"})
