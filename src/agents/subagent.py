"""
Sub-Agent Framework
====================
Generic ReAct loop for domain sub-agents using LangChain native tool calling.

Uses llm.bind_tools() so the LLM returns structured tool_calls — no text parsing needed.
Each iteration: LLM decides tool → execute → ToolMessage → LLM decides next.
Loops until LLM responds with text (no tool calls) or max iterations reached.

Usage:
    from src.agents.subagent import run_subagent
    result = run_subagent(
        domain="code",
        query="explain the architecture of inventory-api",
        service_name="inventory-api",
        namespace="production",
        tools=CODE_TOOLS,
        system_prompt="You are a code analysis agent...",
    )
"""
from __future__ import annotations

import json as _json
from dataclasses import dataclass, field
from typing import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import hashlib as _hashlib

from langchain_core.messages import AIMessage, SystemMessage, HumanMessage, ToolMessage

from src.common.logger import get_logger
from src.core.llm import get_chat_llm

logger = get_logger()

MAX_ITERATIONS = 6
MAX_EVIDENCE_CHARS = 4000
_MAX_SYNTHESIS_CHARS = 12000
TOOL_TIMEOUT_SECONDS = 45
_COMPRESSION_CACHE = {}
_FAILED_DOMAINS = set()
_DOMAIN_MAX_CHARS = {
    "k8s": 5000,
    "gcp": 6000,
    "prometheus": 4500,
    "code": 5000,
    "knowledge": 4000,
}


@dataclass
class Tool:
    """A tool available to the sub-agent."""
    name: str
    description: str
    fn: Callable
    parameters: dict = field(default_factory=dict)


@dataclass
class SubAgentResult:
    """Output of a sub-agent run."""
    answer: str
    tools_called: list[str] = field(default_factory=list)
    iterations: int = 0
    evidence: list[dict] = field(default_factory=list)
    needed_domain: str | None = None  # set by caller (reviewer), not inside the loop


def run_subagent(
    domain: str,
    query: str,
    service_name: str,
    namespace: str,
    tools: list[Tool],
    system_prompt: str = "",
    max_iterations: int = MAX_ITERATIONS,
    state: dict | None = None,
) -> SubAgentResult:
    """
    Run a ReAct sub-agent loop using LangChain native tool calling (bind_tools).

    The LLM sees the tools as structured functions. When it wants to call one,
    it returns a tool_calls list. When it has enough info, it returns plain text.
    """
    if not system_prompt:
        system_prompt = f"You are a {domain} investigation agent. Answer the user's question using the available tools."

    lc_tools = _to_langchain_tools(tools, service_name, namespace, state)
    tool_map = {t.name: t for t in lc_tools}

    llm = get_chat_llm().bind_tools(lc_tools)

    task_msg = query
    if service_name:
        task_msg += f"\n\nService: {service_name}"
    if namespace:
        task_msg += f"\nNamespace: {namespace}"
    # Inject time context so agents scope queries to the correct window
    if state:
        _atr = state.get("active_time_range") or {}
        _incident_time = (
            _atr.get("incident_time")
            or (state.get("parsed_input") or {}).get("incident_time")
        )
        _time_range = _atr.get("time_range") or "30m"
        if _incident_time:
            task_msg += f"\nIncident time: {_incident_time} (use this as the centre of your time window)"
        elif _time_range:
            task_msg += f"\nTime range: last {_time_range}"

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=task_msg),
    ]

    tools_called: list[str] = []
    seen_calls: set[str] = set()  # fix #1: dedup — key is "tool_name:args_json"

    for iteration in range(1, max_iterations + 1):
        try:
            import time as _time
            _llm_start = _time.perf_counter()
            response = llm.invoke(messages)
            _llm_dur = (_time.perf_counter() - _llm_start) * 1000
            from src.common.timing import stop_timer, start_timer
            # Record LLM thinking time
            from src.core.perf_tracker import get_tracker
            _tracker = get_tracker()
            if _tracker:
                _tracker.timings.append({"node": f"subagent:{domain}:llm_iter{iteration}", "duration_ms": round(_llm_dur, 1)})
        except Exception as e:
            if "ExpiredToken" in str(e) or "expired" in str(e).lower():
                from src.core.llm import reset_chat_llm
                reset_chat_llm()
                llm = get_chat_llm().bind_tools(lc_tools)
                response = llm.invoke(messages)
            else:
                logger.warning(f"[subagent:{domain}] LLM error: {e}")
                break

        messages.append(response)

        # No tool calls → LLM is done, response.content is the answer
        if not getattr(response, "tool_calls", None):
            answer = _strip_xml(response.content or "")
            logger.warning(f"[subagent:{domain}] clean_exit iter={iteration} content_len={len(response.content or '')} answer_len={len(answer)} preview={repr(answer[:120])}")
            if answer:
                return SubAgentResult(
                    answer=answer,
                    tools_called=tools_called,
                    iterations=iteration,
                    evidence=[{"tool": t, "iteration": i + 1} for i, t in enumerate(tools_called)],
                )
            # answer empty — if we have tool results already, synthesize now rather than looping
            if tools_called:
                logger.warning(f"[subagent:{domain}] clean_exit empty answer with {len(tools_called)} tools — forcing synthesis")
                break
            break

        # Execute each tool call
        for tc in response.tool_calls:
            tool_name = tc["name"]
            tool_args = tc["args"]

            # fix #1: skip exact duplicate calls — same tool + same args already ran
            call_key = f"{tool_name}:{_json.dumps(tool_args, sort_keys=True, default=str)}"
            if call_key in seen_calls:
                logger.info(f"[subagent:{domain}] skipping duplicate call tool={tool_name}")
                messages.append(ToolMessage(
                    content=f"[Duplicate call skipped — {tool_name} with these args was already called this session]",
                    tool_call_id=tc["id"],
                ))
                continue
            seen_calls.add(call_key)

            tool_fn = tool_map.get(tool_name)
            if not tool_fn:
                result_str = f"Unknown tool: {tool_name}. Available: {list(tool_map.keys())}"
            else:
                import time as _time
                _tool_start = _time.perf_counter()
                result_str = _execute_tool_with_timeout(tool_fn, tool_args, domain, tool_name)
                _tool_dur = (_time.perf_counter() - _tool_start) * 1000
                from src.core.perf_tracker import get_tracker
                _tracker = get_tracker()
                if _tracker:
                    _tracker.timings.append({"node": f"tool:{domain}/{tool_name}", "duration_ms": round(_tool_dur, 1)})
                domain_max = _DOMAIN_MAX_CHARS.get(domain, MAX_EVIDENCE_CHARS)
                if len(result_str) > domain_max and "timeout" not in result_str.lower() and "error" not in result_str.lower():
                    result_str = _compress_tool_output(result_str, tool_name, domain, query)

            tools_called.append(tool_name)
            messages.append(ToolMessage(content=result_str, tool_call_id=tc["id"]))
            logger.info(f"[subagent:{domain}] iteration={iteration} tool={tool_name} result_len={len(result_str)}")

    answer = _synthesize_answer(domain, messages, query, tools_called)
    return SubAgentResult(
        answer=answer,
        tools_called=tools_called,
        iterations=max_iterations,
        evidence=[{"tool": t, "iteration": i + 1} for i, t in enumerate(tools_called)],
    )


def _synthesize_answer(domain: str, messages: list, query: str, tools_called: list[str]) -> str:
    """Synthesize final answer from collected evidence when LLM didn't provide direct answer."""
    logger.warning(f"[subagent:{domain}] exited loop without text answer after {len(tools_called)} tools — running synthesis")
    condensed = _condense_for_synthesis(messages, query)
    try:
        answer = _strip_xml(get_chat_llm().invoke(condensed).content or "")
    except Exception as e:
        logger.warning(f"[subagent:{domain}] synthesis failed: {e}")
        answer = ""
    if not answer:
        tool_results = [msg.content for msg in messages if isinstance(msg, ToolMessage) and msg.content]
        if tool_results:
            answer = "Evidence collected:\n\n" + "\n\n".join(tool_results[:5])
            logger.warning(f"[subagent:{domain}] synthesis empty — falling back to raw tool results, len={len(answer)}")
        else:
            answer = f"Investigation completed but no findings were returned for: {query[:100]}"
    logger.info(f"[subagent:{domain}] synthesis answer_len={len(answer)} answer_preview={repr(answer[:150])}")
    return answer


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sanitize_for_prompt(text: str, max_length: int = 1000) -> str:
    """Sanitize user input to prevent prompt injection attacks."""
    if not isinstance(text, str):
        text = str(text)
    # Truncate to prevent excessively long inputs
    text = text[:max_length]
    # Escape common prompt injection patterns
    text = text.replace("\n\n", " | ").replace("\n", " ")
    return text.strip()


def _execute_tool_with_timeout(tool_fn, tool_args: dict, domain: str, tool_name: str) -> str:
    """Execute tool with timeout protection."""
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(tool_fn.invoke, tool_args)
            result = future.result(timeout=TOOL_TIMEOUT_SECONDS)
            return str(result)
    except FuturesTimeoutError:
        error_msg = f"[Tool timeout] {tool_name} exceeded {TOOL_TIMEOUT_SECONDS}s"
        logger.warning(f"[subagent:{domain}] {error_msg}")
        return error_msg
    except Exception as e:
        return f"Error calling {tool_name}: {e}"


def _get_compression_cache_key(raw: str, tool_name: str, domain: str) -> str:
    """Generate cache key for compression results."""
    content_hash = _hashlib.md5(raw.encode()).hexdigest()[:12]
    return f"{domain}:{tool_name}:{content_hash}"


def _strip_xml(text) -> str:
    import re as _re
    # Bedrock sometimes returns a list of content blocks instead of a plain string
    if isinstance(text, list):
        text = " ".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in text
        )
    text = str(text or "")
    text = _re.sub(r'<tool_call>.*?</tool_call>', '', text, flags=_re.DOTALL)
    text = _re.sub(r'<tool_response>.*?</tool_response>', '', text, flags=_re.DOTALL)
    return _re.sub(r'</?tool_(?:call|response)>', '', text).strip()


# Domain-specific compression rules for tool output
_COMPRESSION_RULES = {
    "k8s": (
        "- PRESERVE: pod state changes, crashes, restarts, probe failures, status transitions\n"
        "- PRESERVE: error messages, exception logs, resource limits breached\n"
        "- PRESERVE: container names, image tags, replicas, timestamps of events\n"
        "- SUMMARIZE: successful pod startups, healthy resource usage (e.g., '8 pods running normally')"
    ),
    "gcp": (
        "- PRESERVE: error traces, exceptions, stack traces, error codes, anomalous spans\n"
        "- PRESERVE: span names, service names, latencies, status codes (esp. 5xx)\n"
        "- PRESERVE: log severity (ERROR, FATAL, WARNING), timestamps, trace IDs\n"
        "- SUMMARIZE: successful log entries, healthy spans (e.g., '45 successful requests')"
    ),
    "prometheus": (
        "- PRESERVE: metric values, time ranges, thresholds exceeded, anomaly points\n"
        "- PRESERVE: exact numbers for error rate, latency percentiles (p50, p95, p99), throughput\n"
        "- PRESERVE: spike times, dips, correlation with other metrics\n"
        "- SUMMARIZE: normal/expected metric ranges (e.g., 'CPU 30-40% average')"
    ),
    "code": (
        "- PRESERVE: recent MR/commit messages, file names, diff content, deployment dates\n"
        "- PRESERVE: version tags, branch names, author, deployment status\n"
        "- PRESERVE: failure reasons, test failures, linting errors\n"
        "- SUMMARIZE: archived/old commits (e.g., '12 commits > 30 days old')"
    ),
    "knowledge": (
        "- PRESERVE: dependency chain, service relationships, known failure patterns\n"
        "- PRESERVE: runbook links, on-call info, blast radius analysis\n"
        "- PRESERVE: similar past incident details, root causes\n"
        "- SUMMARIZE: unrelated services, historical noise"
    ),
}

def _get_compression_rules(domain: str) -> str:
    """Get domain-specific compression rules, with sensible defaults."""
    base_rules = _COMPRESSION_RULES.get(domain, _COMPRESSION_RULES["k8s"])
    return (
        f"{base_rules}\n"
        f"- NEVER summarize timestamps or identifiers (pod names, trace IDs, etc.)\n"
        f"- Keep under 4000 characters\n"
        f"- Output ONLY the compressed data, no explanations or commentary"
    )

def _compress_tool_output(raw: str, tool_name: str, domain: str, query: str) -> str:
    """Use LLM to compress large tool output with domain-aware rules and caching."""
    from src.core.llm import invoke_bedrock_raw
    cache_key = _get_compression_cache_key(raw, tool_name, domain)
    if cache_key in _COMPRESSION_CACHE:
        logger.info(f"[subagent] compression cache hit {domain}/{tool_name}")
        return _COMPRESSION_CACHE[cache_key]
    rules = _get_compression_rules(domain)
    safe_query = _sanitize_for_prompt(query)
    safe_raw = _sanitize_for_prompt(raw, max_length=6000)
    prompt = (
        f"Compress this {domain} tool output for an investigation agent.\n"
        f"Tool: {tool_name} | Query: {safe_query}\n\n"
        f"RULES:\n{rules}\n\n"
        f"RAW OUTPUT ({len(raw)} chars):\n{safe_raw}\n\nCOMPRESSED:"
    )
    try:
        compressed = invoke_bedrock_raw(prompt, max_tokens=1500)
        _COMPRESSION_CACHE[cache_key] = compressed
        logger.info(f"[subagent] compressed {domain}/{tool_name}: {len(raw)} -> {len(compressed)} chars")
        return compressed
    except Exception as e:
        logger.warning(f"[subagent] compression failed for {domain}/{tool_name}: {e}")
        fallback = raw[:MAX_EVIDENCE_CHARS]
        _COMPRESSION_CACHE[cache_key] = fallback
        return fallback


def _condense_for_synthesis(messages: list, query: str) -> list:
    """
    Condense full message history for synthesis.
    Keeps: system prompt, tool results, and non-empty AI reasoning text.
    Drops: AI messages that only contain tool_calls (no content).
    """
    condensed = []
    if messages and isinstance(messages[0], SystemMessage):
        condensed.append(messages[0])

    evidence_parts = []
    total_chars = 0
    safe_query = _sanitize_for_prompt(query)

    for msg in messages:
        # fix #3: include AI reasoning text (not just tool results)
        if isinstance(msg, AIMessage):
            raw_content = msg.content or ""
            if isinstance(raw_content, list):
                raw_content = " ".join(
                    block.get("text", "") if isinstance(block, dict) else str(block)
                    for block in raw_content
                )
            reasoning = str(raw_content).strip()
            if reasoning and not getattr(msg, "tool_calls", None):
                # Final answer attempt — skip, we'll synthesize fresh
                continue
            if reasoning and getattr(msg, "tool_calls", None):
                # Intermediate reasoning before a tool call — worth keeping
                truncated = reasoning[:500]
                if total_chars + len(truncated) <= _MAX_SYNTHESIS_CHARS:
                    evidence_parts.append(f"[Reasoning]: {truncated}")
                    total_chars += len(truncated)

        elif isinstance(msg, ToolMessage):
            content = msg.content or ""
            truncated = content[:2000] if len(content) > 2000 else content
            if total_chars + len(truncated) > _MAX_SYNTHESIS_CHARS:
                evidence_parts.append("[... additional evidence truncated for synthesis ...]")
                break
            evidence_parts.append(truncated)
            total_chars += len(truncated)

    evidence_block = "\n\n---\n\n".join(evidence_parts)

    condensed.append(HumanMessage(
        content=f"Original question: {safe_query}\n\n"
                f"Evidence collected from {len(evidence_parts)} tool calls:\n\n"
                f"{evidence_block}\n\n"
                f"Based on all the evidence above, provide your final answer to the original question. "
                f"Be thorough and specific. Reference file paths and code. Do not output tool calls."
    ))

    return condensed


# ── Reviewer (used by direct_agent_graph, not inside the ReAct loop) ─────────

DOMAIN_CAPABILITIES = {
    "k8s":        "Runtime container state: pods running/crashing/restarting, container logs, probe failures, HPA scaling.",
    "gcp":        "Cloud observability: Cloud Logging entries, distributed traces, error reports, monitoring alerts.",
    "prometheus": "Time-series metrics: CPU/memory over time, latency percentiles, error rate trends, throughput.",
    "code":       "Codebase: recent merge requests, deployment history, file structure, diffs, architecture.",
    "knowledge":  "Service relationships: dependency map, blast radius, runbooks, similar past incidents.",
}


def review_answers(query: str, answers: list[dict]) -> dict:
    """
    Grade the accumulated answers and decide what to do next.

    answers: list of {"domain": str, "answer": str}

    Returns:
        {"verdict": "done"|"need_domain", "next_domain": str|None, "reason": str}
    """
    global _FAILED_DOMAINS
    combined = "\n\n".join(
        f"[{a['domain'].upper()} agent]:\n{_sanitize_for_prompt(a['answer'][:5000])}" for a in answers
    )
    logger.warning(f"[reviewer] combined_len={len(combined)} combined_preview={repr(combined[:300])}")
    caps = "\n".join(f"- {d}: {cap}" for d, cap in DOMAIN_CAPABILITIES.items())
    already_used_list = [a["domain"] for a in answers]
    already_used = ", ".join(already_used_list)
    total_rounds = len(answers)
    safe_query = _sanitize_for_prompt(query)
    for answer in answers:
        if "[Agent failed]" in answer.get("answer", ""):
            _FAILED_DOMAINS.add(answer["domain"])

    prompt = (
        f"You are a reviewer for an AI investigation system.\n\n"
        f"User question: {safe_query}\n\n"
        f"Agents already run ({total_rounds}): {already_used}\n\n"
        f"Available domains:\n{caps}\n\n"
        f"Accumulated answers:\n{combined}\n\n"
        f"Decide:\n"
        f"- If the question is answered with concrete, specific information -> respond: DONE: <one-line summary>\n"
        f"- If another domain would add ESSENTIAL missing information (not just nice-to-have) -> respond: NEED <domain>: <exactly what to look for>\n"
        f"Rules:\n"
        f"- BIAS TOWARD DONE. If the answer has substance and directly addresses the question, say DONE.\n"
        f"- Only suggest another domain if the current answer is MISSING critical information the user explicitly asked for.\n"
        f"- For guidance/how-to/integration questions: if code agent ran and gave a real answer, say DONE.\n"
        f"- If an agent answer contains '[Agent failed]', that domain is exhausted — do NOT suggest it again.\n"
        f"- FORBIDDEN domains (already ran, DO NOT suggest): {already_used}\n"
        f"- Do NOT suggest knowledge just because topology wasn't shown -- only if topology is ESSENTIAL.\n"
        f"- Do NOT suggest prometheus/gcp/k8s for code architecture or integration questions.\n"
        f"- Only suggest code if the user explicitly asked about specific source code contents or recent code changes.\n"
        f"Respond with ONLY one line."
    )
    try:
        resp = get_chat_llm().invoke([HumanMessage(content=prompt)])
        verdict_line = (resp.content or "").strip().splitlines()[0]
        logger.info(f"[reviewer] verdict={verdict_line[:120]}")

        if verdict_line.upper().startswith("DONE"):
            return {"verdict": "done", "next_domain": None, "reason": verdict_line[4:].strip(" :")}

        if verdict_line.upper().startswith("NEED "):
            rest = verdict_line[5:].strip()
            parts = rest.split(":", 1)
            domain = parts[0].strip().lower()
            reason = parts[1].strip() if len(parts) > 1 else "additional data needed"
            if domain in DOMAIN_CAPABILITIES:
                if domain in _FAILED_DOMAINS:
                    logger.info(f"[reviewer] domain {domain} previously failed, skipping")
                    return {"verdict": "done", "next_domain": None, "reason": f"domain {domain} exhausted"}
                if domain not in already_used_list:
                    return {"verdict": "need_domain", "next_domain": domain, "reason": reason}
                else:
                    logger.info(f"[reviewer] same-domain retry requested: {domain} reason={reason[:60]}")
                    return {"verdict": "need_domain", "next_domain": domain, "reason": reason, "same_domain": True}

        # Fallback — treat as done
        return {"verdict": "done", "next_domain": None, "reason": verdict_line}
    except Exception as e:
        logger.warning(f"[reviewer] failed: {e}")
        return {"verdict": "done", "next_domain": None, "reason": "reviewer error"}


# ── Tool conversion ───────────────────────────────────────────────────────────

def _to_langchain_tools(tools: list[Tool], service_name: str, namespace: str, state: dict | None) -> list:
    """Convert our Tool dataclass to LangChain StructuredTool for bind_tools."""
    from langchain_core.tools import StructuredTool
    from pydantic import create_model, Field
    from typing import Optional

    lc_tools = []
    for t in tools:
        fields = {}
        for param_name, param_type in (t.parameters or {}).items():
            if param_type == "int":
                fields[param_name] = (Optional[int], Field(default=None, description=param_name))
            else:
                fields[param_name] = (Optional[str], Field(default=None, description=param_name))

        def _make_wrapper(tool_fn, tool_params, svc=service_name, ns=namespace, st=state):
            def wrapper(**kwargs):
                if "service_name" in tool_params and not kwargs.get("service_name"):
                    kwargs["service_name"] = svc
                if "namespace" in tool_params and not kwargs.get("namespace"):
                    kwargs["namespace"] = ns
                kwargs = {k: v for k, v in kwargs.items() if v is not None}
                try:
                    return tool_fn(**kwargs, _state=st) if st else tool_fn(**kwargs)
                except TypeError:
                    return tool_fn(**kwargs)
            return wrapper

        wrapper = _make_wrapper(t.fn, t.parameters or {})

        if fields:
            InputModel = create_model(f"{t.name}_input", **fields)
            lc_tool = StructuredTool.from_function(
                func=wrapper,
                name=t.name,
                description=t.description,
                args_schema=InputModel,
            )
        else:
            lc_tool = StructuredTool.from_function(
                func=wrapper,
                name=t.name,
                description=t.description,
            )
        lc_tools.append(lc_tool)

    return lc_tools
