"""
Conversation Transition Detector
==================================
LLM-driven classification of whether a user message continues the current
investigation or starts a new one. No hardcoded keyword matching.
"""

import json
from src.common.logger import get_logger

logger = get_logger()

# Kept for backward-compat import in chat_graph._looks_like_new_investigation
_NEW_INVESTIGATION_SIGNALS = set()


def detect_transition(
    raw: str,
    preserved_canonical: str,
    preserved_repo_slug: str,
    preserved_namespace: str,
    chat_history: list,
    new_repo_slug: str = "",
    previous_findings_summary: str = "",
) -> dict:
    """
    Uses LLM to decide if message continues current investigation or starts new one.
    Only hard override: a new repo URL that differs from the active one.
    """
    # Hard override: explicit new repo URL always wins (no LLM needed)
    if new_repo_slug and new_repo_slug != preserved_repo_slug:
        result = _make(
            "new_investigation", 0.98,
            f"new repo slug={new_repo_slug} differs from active={preserved_repo_slug}",
            referenced_repo=new_repo_slug, carry=False,
        )
        logger.info(f"[transition] hard_override=new_repo carry=False")
        return result

    # LLM decides
    result = _llm_classify(
        raw, preserved_canonical, preserved_repo_slug,
        preserved_namespace, chat_history, previous_findings_summary,
    )
    logger.info(
        f"[transition] result={result['transition']} "
        f"confidence={result['confidence']:.2f} "
        f"carry={result['should_carry_context']} "
        f"reason={result['reason']}"
    )
    return result


def _llm_classify(
    raw: str,
    preserved_canonical: str,
    preserved_repo_slug: str,
    preserved_namespace: str,
    chat_history: list,
    previous_findings_summary: str = "",
) -> dict:
    try:
        from src.core.llm import get_chat_llm
        from langchain_core.prompts import ChatPromptTemplate

        recent_history = ""
        for msg in (chat_history or [])[-4:]:
            if isinstance(msg, dict):
                role = msg.get("role", "user")
                content = str(msg.get("content", ""))[:300]
                recent_history += f"{role}: {content}\n"

        findings_block = ""
        if previous_findings_summary:
            findings_block = previous_findings_summary[:1500]

        prompt = ChatPromptTemplate.from_messages([
            ("system", """The user is chatting with an incident investigation assistant. The conversation is currently about "{service}" in "{namespace}".

Previous findings:
{findings}

Recent messages:
{history}

Based on the user's new message, tell me whether they are still talking about the same thing or switching to a completely different service. Only say "new_investigation" if they explicitly name a different service. Anything else — follow-ups, pronouns like "it" or "this", requests to dig deeper, vague questions — means they are still on the same topic.

Return JSON only: {{"transition": "continue_existing" or "new_investigation", "confidence": number, "reason": "why", "referenced_service": "which service they mean", "should_carry_context": true or false}}"""),
            ("human", "{message}"),
        ])

        llm = get_chat_llm()
        chain = prompt | llm
        response = chain.invoke({
            "message": raw,
            "service": preserved_canonical or "none",
            "namespace": preserved_namespace or "none",
            "history": recent_history or "none",
            "findings": findings_block or "none",
        })

        text = (response.content if hasattr(response, "content") else str(response)).strip()
        if text.startswith("```"):
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]

        data = json.loads(text.strip())
        transition = data.get("transition", "continue_existing")
        if transition not in ("continue_existing", "new_investigation"):
            transition = "continue_existing"

        return {
            "transition": transition,
            "confidence": float(data.get("confidence", 0.8)),
            "reason": data.get("reason", ""),
            "referenced_service": data.get("referenced_service", ""),
            "referenced_repo": data.get("referenced_repo", ""),
            "referenced_namespace": data.get("referenced_namespace", ""),
            "should_carry_context": bool(data.get("should_carry_context", transition == "continue_existing")),
        }

    except Exception as e:
        logger.warning(f"[transition] LLM failed: {e}, defaulting to continue_existing")
        return _make("continue_existing", 0.6, f"llm_error_fallback: {str(e)[:60]}", carry=True)


def _make(
    transition: str,
    confidence: float,
    reason: str,
    referenced_service: str = "",
    referenced_repo: str = "",
    referenced_namespace: str = "",
    carry: bool = True,
) -> dict:
    return {
        "transition": transition,
        "confidence": round(confidence, 3),
        "reason": reason,
        "referenced_service": referenced_service,
        "referenced_repo": referenced_repo,
        "referenced_namespace": referenced_namespace,
        "should_carry_context": carry,
    }
