"""
Knowledge Direct Fetcher — no LLM synthesis.
Used for: show topology, show dependencies, show runbook, show upstream/downstream
"""
from __future__ import annotations
from src.common.logger import get_logger

logger = get_logger()


def fetch_topology(state: dict) -> dict | None:
    """Fetch service dependency topology from the dependency map."""
    try:
        from src.integrations.knowledge_graph.dependency_map import load_map, format_map, get_dependencies

        parsed  = state.get("parsed_input") or {}
        service = parsed.get("service_name") or state.get("canonical_service_name") or ""
        raw     = (state.get("raw_input") or "").lower()

        dep_map = load_map()
        if not dep_map or not dep_map.get("services"):
            return _finding("Dependency map not built",
                            "Run `python scripts/setup_fresh.py` to build the dependency map.", "low")

        if service and service != "unknown":
            # Service-specific topology
            services = dep_map.get("services", {})
            svc_data = services.get(service, {})
            deps     = svc_data.get("dependencies") or []
            exposed  = svc_data.get("exposed_endpoints") or []

            # Find who calls this service (upstream)
            upstream = []
            for svc_name, svc_info in services.items():
                for d in (svc_info.get("dependencies") or []):
                    if d.get("target_service") == service:
                        upstream.append(svc_name)

            downstream = [d.get("target_service", "") for d in deps]

            sections = []
            if upstream:
                sections.append({"title": f"Upstream ({len(upstream)} callers)", "type": "summary",
                                  "content": upstream, "collapsed": False})
            if downstream:
                sections.append({"title": f"Downstream ({len(downstream)} dependencies)", "type": "summary",
                                  "content": [f"{d.get('target_service','')} [{d.get('call_type','?')}]"
                                              for d in deps],
                                  "collapsed": False})
            if exposed:
                sections.append({"title": "Exposed Endpoints", "type": "summary",
                                  "content": exposed[:10], "collapsed": True})
            if not sections:
                sections.append({"title": "Topology", "type": "summary",
                                  "content": f"No dependency data found for {service}.",
                                  "collapsed": False})

            conf = "high" if deps or upstream else "low"
            summary_text = f"Topology for {service}: {len(upstream)} upstream, {len(downstream)} downstream"
            logger.info(f"[fetch_topology] service={service} upstream={len(upstream)} downstream={len(downstream)}")

        else:
            # Full platform map
            full_map = format_map(dep_map)
            sections = [
                {"title": "Platform Dependency Map", "type": "summary",
                 "content": full_map[:3000], "collapsed": False},
            ]
            conf = "high"
            total = len(dep_map.get("services", {}))
            summary_text = f"Platform topology: {total} services"
            logger.info(f"[fetch_topology] full map services={total}")

        next_checks = [
            f"Check blast radius: `show blast radius for {service}`" if service and service != "unknown" else "Filter by service: `show topology for <service>`",
            "Check upstream health if downstream failures observed",
        ]
        return _finding(summary_text, sections, conf, next_checks)

    except Exception as e:
        logger.warning(f"[fetch_topology] failed: {e}")
        return None


def fetch_runbook(state: dict) -> dict | None:
    """Fetch runbook/playbook for a service from knowledge graph."""
    try:
        from src.integrations.knowledge_graph.tools import get_runbook_for_service

        parsed  = state.get("parsed_input") or {}
        service = parsed.get("service_name") or state.get("canonical_service_name") or ""

        if not service or service == "unknown":
            return _finding("No service specified",
                            "Specify a service. Example: `show runbook for catalog-api`", "low")

        logger.info(f"[fetch_runbook] service={service}")
        runbook = get_runbook_for_service(service)

        if not runbook or "not found" in str(runbook).lower():
            return _finding(f"No runbook for {service}",
                            f"No runbook found for `{service}`. Check Confluence or create one.", "low")

        sections = [
            {"title": f"Runbook — {service}", "type": "summary",
             "content": str(runbook)[:3000], "collapsed": False},
        ]
        return _finding(f"Runbook for {service}", sections, "high",
                        next_checks=["Follow runbook steps in order", "Escalate if steps don't resolve"])

    except Exception as e:
        logger.warning(f"[fetch_runbook] failed: {e}")
        return None


def _finding(summary: str, sections, confidence: str, next_checks: list = None) -> dict:
    return {
        "knowledge_findings": {
            "issue": summary, "summary": summary,
            "suspected_root_cause": "", "confidence": confidence,
            "severity": "info", "evidence": [], "limitations": [],
            "agent": "knowledge", "_query_type": "knowledge_direct",
            "_knowledge_direct": {
                "summary": summary,
                "sections": sections if isinstance(sections, list) else [],
                "next_checks": next_checks or [],
            },
        }
    }
