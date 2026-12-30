"""
Knowledge Sub-Agent Tools
==========================
Tools available to the Knowledge ReAct sub-agent.
Each wraps an existing knowledge graph or confluence integration function.
"""
from __future__ import annotations

from src.agents.subagent import Tool
from src.common.logger import get_logger

logger = get_logger()


# ── Tool implementations ──────────────────────────────────────────────────────

def _get_topology(service_name: str = "", **_) -> str:
    from src.integrations.knowledge_graph.dependency_map import load_map, format_map
    dep_map = load_map()
    if not dep_map or not dep_map.get("services"):
        return "Dependency map not built. Run setup_fresh.py."

    if service_name and service_name != "unknown":
        services = dep_map.get("services", {})
        svc_data = services.get(service_name, {})
        deps = svc_data.get("dependencies") or []
        upstream = [
            svc_name for svc_name, svc_info in services.items()
            for d in (svc_info.get("dependencies") or [])
            if d.get("target_service") == service_name
        ]
        downstream = [d.get("target_service", "") for d in deps]
        lines = [f"Topology for {service_name}:"]
        lines.append(f"  Upstream ({len(upstream)}): {', '.join(upstream[:10])}")
        lines.append(f"  Downstream ({len(downstream)}): {', '.join(downstream[:10])}")
        if deps:
            lines.append("  Dependencies:")
            for d in deps[:10]:
                lines.append(f"    → {d.get('target_service','')} [{d.get('call_type','?')}]")
        return "\n".join(lines)
    return format_map(dep_map)[:4000]


def _get_blast_radius(service_name: str, max_depth: int = 4, **_) -> str:
    from src.integrations.knowledge_graph.dependency_core import format_blast_radius
    return format_blast_radius(service_name=service_name, max_depth=max_depth)


def _search_runbook(service_name: str, **_) -> str:
    try:
        from src.graph.utils.knowledge_tools import _search_runbook as _kb_search
        result = _kb_search(service_name)
        if not result or "not found" in str(result).lower():
            return f"No runbook found for {service_name}."
        return str(result)[:4000]
    except Exception as e:
        return f"Runbook search failed: {e}"


def _get_service_profile(service_name: str, **_) -> str:
    """Return the full service profile (product + tech + structure) if available,
    falling back to basic registry info."""
    # Try cached profile first (the rich markdown version)
    try:
        from src.pipeline.service_profiler import get_profile_context_for_agent
        profile = get_profile_context_for_agent(service_name)
        if profile and len(profile) > 100:
            return profile[:6000]
    except Exception:
        pass

    # Fallback: basic registry info
    import json
    from pathlib import Path
    reg_path = Path("data/service_registry.json")
    if not reg_path.exists():
        return "Service registry not found."
    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        for ns_data in reg.values():
            services = ns_data.get("services", {}) if isinstance(ns_data, dict) else {}
            if service_name in services:
                svc = services[service_name]
                lines = [f"Service: {service_name}"]
                lines.append(f"  Namespace: {svc.get('namespace', '?')}")
                lines.append(f"  Components: {list(svc.get('components', {}).keys())}")
                obs = svc.get("observability", {}).get("metric_profile", {})
                if obs:
                    lines.append(f"  Metrics source: {obs.get('source', '?')}")
                deps = svc.get("dependencies", {})
                if deps.get("upstream"):
                    lines.append(f"  Upstream deps: {[d.get('service') for d in deps['upstream'][:5]]}")
                return "\n".join(lines)
        return f"Service '{service_name}' not found in registry."
    except Exception as e:
        return f"Profile lookup failed: {e}"


def _get_dependency_map(**_) -> str:
    from src.integrations.knowledge_graph.dependency_map import load_map, format_map
    dep_map = load_map()
    if not dep_map:
        return "Dependency map not built."
    return format_map(dep_map)[:4000]


def _search_confluence(query: str, **_) -> str:
    from src.integrations.confluence.confluence import search_confluence
    return search_confluence.func(query=query)


def _search_architecture(query: str, **_) -> str:
    from src.core.pageindex import search_architecture_doc
    return search_architecture_doc(query)


def _get_causal_chain(service_name: str, **_) -> str:
    from src.integrations.knowledge_graph.dependency_core import format_causal_chain_downstream
    return format_causal_chain_downstream(root_service=service_name)


def _find_similar_incidents(services: str, symptoms: str = "", **_) -> str:
    from src.integrations.knowledge_graph.dependency_core import format_similar_incidents
    svc_list = [s.strip() for s in services.split(",") if s.strip()]
    sym_list = [s.strip() for s in symptoms.split(",") if s.strip()] if symptoms else []
    return format_similar_incidents(incident_services=svc_list, symptoms=sym_list)


def _get_dependency_confidence(**_) -> str:
    from src.integrations.knowledge_graph.dependency_core import format_dependency_map_with_confidence
    return format_dependency_map_with_confidence()


def _explain_dependency(source_service: str, target_service: str, **_) -> str:
    from src.integrations.knowledge_graph.dependency_core import explain_service_dependency
    return explain_service_dependency(source_service, target_service)


# ── Tool definitions ──────────────────────────────────────────────────────────

KNOWLEDGE_TOOLS: list[Tool] = [
    Tool(
        name="get_topology",
        description="Get upstream/downstream dependencies for a service. Shows who calls it and what it calls.",
        fn=_get_topology,
        parameters={"service_name": "str"},
    ),
    Tool(
        name="get_blast_radius",
        description="Calculate blast radius and cascading impact if a service fails. Shows severity score, impacted services, and critical paths.",
        fn=_get_blast_radius,
        parameters={"service_name": "str", "max_depth": "int"},
    ),
    Tool(
        name="get_causal_chain",
        description="Build downstream incident impact chain from a root service. Shows how failure propagates through dependencies.",
        fn=_get_causal_chain,
        parameters={"service_name": "str"},
    ),
    Tool(
        name="explain_dependency",
        description="Explain how one service depends on another — endpoint, protocol, confidence, observations.",
        fn=_explain_dependency,
        parameters={"source_service": "str", "target_service": "str"},
    ),
    Tool(
        name="search_runbook",
        description="Find runbook/playbook for a service. Returns operational procedures for handling incidents.",
        fn=_search_runbook,
        parameters={"service_name": "str"},
    ),
    Tool(
        name="get_service_profile",
        description="Get detailed service profile: what it does, tech stack, project structure, components, dependencies. Returns rich context if profile is cached.",
        fn=_get_service_profile,
        parameters={"service_name": "str"},
    ),
    Tool(
        name="get_dependency_map",
        description="Get the full platform dependency map showing all service connections.",
        fn=_get_dependency_map,
        parameters={},
    ),
    Tool(
        name="get_dependency_confidence",
        description="Show the full dependency map with confidence scores and stale edge status. Use to assess reliability of topology data.",
        fn=_get_dependency_confidence,
        parameters={},
    ),
    Tool(
        name="find_similar_incidents",
        description="Find historically similar incidents by service and symptom overlap. Pass services as comma-separated string, symptoms as comma-separated string.",
        fn=_find_similar_incidents,
        parameters={"services": "str", "symptoms": "str"},
    ),
    Tool(
        name="search_confluence",
        description="Search Confluence wiki pages by topic. Use for team documentation, project pages, runbooks, or any internal wiki content.",
        fn=_search_confluence,
        parameters={"query": "str"},
    ),
    Tool(
        name="search_architecture",
        description="Search the locally parsed architecture document tree. Use when the user asks about a specific module, endpoint, middleware, error handling, or architectural detail.",
        fn=_search_architecture,
        parameters={"query": "str"},
    ),
]

KNOWLEDGE_SYSTEM_PROMPT = """You are a platform topology and operational knowledge expert. You help users understand how services connect, what their dependencies are, and what operational procedures exist.

You have access to the service registry, dependency maps, runbook database, Confluence wiki, and architecture documentation. Your job is to answer questions about service relationships and operational context.

Think step by step:
- If the user asks "what depends on X" or "what does X call", use get_topology to see upstream callers and downstream dependencies.
- If the user asks about blast radius or impact of a failure, use get_blast_radius to calculate the cascading impact score and list all affected services.
- If the user asks how failure propagates from a service, use get_causal_chain to trace the downstream impact path.
- If the user asks how two specific services are connected, use explain_dependency to see the exact endpoint, protocol, and confidence.
- If the user asks about operational procedures or how to handle an issue, use search_runbook to find relevant playbooks.
- If the user asks about a service's configuration or what namespace/components it has, use get_service_profile.
- If the user wants a full platform overview, use get_dependency_map. For confidence details, use get_dependency_confidence.
- If the user asks about past incidents or "has this happened before", use find_similar_incidents.
- If the user asks about internal documentation, team processes, or product details, use search_confluence.
- If the user asks about code architecture, module design, or endpoint documentation, use search_architecture.

When explaining dependencies, be clear about the direction: "A calls B" means A is upstream of B. If A fails, B might still work. If B fails, A will see errors."""
