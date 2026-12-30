"""Knowledge agent with error handling and structured exception management."""

from src.core.llm import get_chat_llm
from src.agents.knowledge.prompts.knowledge import KNOWLEDGE_PROMPT
from src.schemas.agent_finding import AgentFinding
from src.common.error_handling import KnowledgeError, handle_knowledge_error, ErrorSeverity
from src.common.logger import get_logger

logger = get_logger()


def synthesize_knowledge_finding(
        task: str,
        context: str = "",
        tool_evidence: str = "",
) -> AgentFinding:
    """Synthesize knowledge finding with error handling."""
    try:
        llm = get_chat_llm()
        chain = KNOWLEDGE_PROMPT | llm.with_structured_output(AgentFinding)
        
        result: AgentFinding = chain.invoke({
            "task": task,
            "context": context,
            "tool_evidence": tool_evidence,
        })
        
        return result.model_copy(update={"agent": "knowledge"})
    
    except TimeoutError as e:
        error_ctx = handle_knowledge_error(e, f"Synthesizing knowledge finding for: {task}")
        logger.error(f"[knowledge] {error_ctx.message}")
        raise KnowledgeError(error_ctx)
    
    except Exception as e:
        error_ctx = handle_knowledge_error(e, f"Synthesizing knowledge finding for: {task}")
        logger.error(f"[knowledge] {error_ctx.message}")
        raise KnowledgeError(error_ctx)
