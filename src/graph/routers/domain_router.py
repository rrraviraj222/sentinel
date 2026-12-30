"""
Domain Router
==============
LLM-based router that classifies a user query into:
  - domain: k8s | gcp | prometheus | code | knowledge | full_incident
  - complexity: simple | agentic

Simple queries → fast direct fetchers (show pods, show logs, show cpu)
Agentic queries → ReAct sub-agent with tools (explain, investigate, compare, find)

No keyword fallback needed — the outer intent_router already handles domain
selection via keywords. This router only refines the complexity decision.
If LLM fails, we default to "agentic" (safe fallback — sub-agent can handle anything).
"""
from __future__ import annotations

from dataclasses import dataclass
from src.common.logger import get_logger

logger = get_logger()

VALID_DOMAINS = ("k8s", "gcp", "prometheus", "code", "knowledge", "full_incident")
VALID_COMPLEXITY = ("simple", "agentic")


@dataclass
class DomainRoute:
    domain: str
    complexity: str
    service_name: str = ""
    confidence: float = 0.9
    reason: str = ""


def route_domain(raw: str, state: dict | None = None) -> DomainRoute:
    """Classify query into domain + complexity using LLM."""
    try:
        if not raw.strip():
            return DomainRoute(domain="knowledge", complexity="simple", reason="empty input")

        prev_domain = ""
        if state:
            prev_domain = state.get("previous_domain", "") or state.get("router_classified_domain", "")

        try:
            return _llm_route(raw, prev_domain=prev_domain)
        except Exception as e:
            logger.warning(f"[domain_router] LLM failed: {e}, defaulting to agentic")
            return DomainRoute(domain="knowledge", complexity="agentic", confidence=0.0, reason=f"llm_error: {str(e)[:60]}")
    except OSError:
        return DomainRoute(domain="knowledge", complexity="agentic", reason="oserror")


def _llm_route(raw: str, prev_domain: str = "") -> DomainRoute:
    """Use LLM to classify domain and complexity via LangChain prompt | llm."""
    from src.core.llm import get_chat_llm
    from langchain_core.prompts import ChatPromptTemplate
    import json

    prev_context = (
        f"Previous turn domain: {prev_domain}. Only switch domain if the user message has an explicit signal for a different one."
        if prev_domain else ""
    )

    system_msg = """You are a query router for an incident investigation platform.

Given a user query, decide two things:
1. Which domain should handle it
2. Whether it's a simple lookup or needs agentic reasoning

Return ONLY a JSON object:
{{"domain": "...", "complexity": "...", "service_name": "...", "confidence": 0.0, "reason": "..."}}

confidence: how certain you are about the domain (0.0-1.0). Set HIGH (>=0.90) only when the message has an EXPLICIT domain signal (e.g. "show pods" -> k8s=0.95). Set LOWER (0.70-0.85) for vague follow-ups."""

    if prev_context:
        system_msg += "\n" + prev_context

    system_msg += """

## Domains

**k8s** — Anything about Kubernetes resources: pods, deployments, replica sets, services, events, container logs, restarts, liveness/readiness probes, HPA scaling, node status, RabbitMQ queues/consumers/connections. If the user asks about pod logs or container output, this is k8s even though it involves "logs". If the user asks about RabbitMQ, message queues, consumers, or messaging health for a service, this is k8s (broker details are discovered from K8s deployment env vars).

**gcp** — Google Cloud Platform observability: Cloud Logging entries, distributed traces, trace IDs, GCP error reporting, Cloud Monitoring alerts. This is for cloud-level logs (not pod logs) and distributed tracing across services.

**prometheus** — Metrics and resource monitoring: CPU usage, memory consumption, request latency percentiles, error rates, throughput, pod resource utilization. Anything that would come from Prometheus/GMP time-series data.

**code** — Source code and CI/CD: GitLab merge requests, code architecture, file structure, recent deployments, diffs, commit history, pipeline status. If someone asks "what does this service do" or "explain the code", this is code.

**knowledge** — Service topology and operational knowledge: dependency maps, upstream/downstream relationships, blast radius analysis, runbooks, service profiles. Questions about how services connect to each other.

**full_incident** — Root cause analysis across multiple domains: "why did X fail", "what caused the outage", "investigate the incident". These need evidence from multiple sources (logs + metrics + code + topology) to answer properly.

## Complexity

**simple** — A straightforward data lookup that returns one type of data without reasoning. Examples: "show pods for catalog-api", "list recent MRs", "show CPU for inventory-api", "get events in production", "show topology for order-service". The answer is just the data itself.

**agentic** — Requires the agent to think, call multiple tools, and synthesize an answer. Examples: "explain the architecture of inventory-api", "why is forecast-service restarting", "find where RabbitMQ config is defined", "compare the last two MRs", "what's the dependency flow from catalog-api to the database". The answer requires reasoning over multiple pieces of data.

## Rules
- If the user says "show", "list", "get", "status of" followed by a resource type → simple
- If the user says "why", "explain", "investigate", "find where", "how does", "compare", "understand" → agentic
- If unclear, default to agentic (the sub-agent can handle simple queries too, just slower)
- Extract the service name if mentioned (e.g. "catalog-api", "inventory-api", "order-service")"""

    prompt = ChatPromptTemplate.from_messages([
        ("system", system_msg),
        ("human", "{query}"),
    ])

    llm = get_chat_llm()
    chain = prompt | llm
    response = chain.invoke({"query": raw})
    text = (response.content if hasattr(response, "content") else str(response)).strip()

    # Parse JSON from response
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    if text.startswith("json"):
        text = text[4:].strip()

    data = json.loads(text)

    domain = data.get("domain", "knowledge")
    if domain not in VALID_DOMAINS:
        domain = "knowledge"
    complexity = data.get("complexity", "agentic")
    if complexity not in VALID_COMPLEXITY:
        complexity = "agentic"

    return DomainRoute(
        domain=domain,
        complexity=complexity,
        service_name=data.get("service_name", ""),
        confidence=float(data.get("confidence", 0.85)),
        reason=data.get("reason", "llm classification"),
    )
