"""RabbitMQ domain agent."""

from src.core.llm import get_chat_llm
from src.agents.rabbitmq.prompts.rabbitmq import RABBITMQ_PROMPT
from src.schemas.agent_finding import AgentFinding


def synthesize_rabbitmq_finding(
        task: str,
        context: str = "",
        tool_evidence: str = "",
) -> AgentFinding:
    llm = get_chat_llm()
    chain = RABBITMQ_PROMPT | llm.with_structured_output(AgentFinding)
    result: AgentFinding = chain.invoke({
        "task": task,
        "context": context,
        "tool_evidence": tool_evidence,
    })
    return result.model_copy(update={"agent": "rabbitmq"})
