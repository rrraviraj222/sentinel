"""
Prometheus/GMP Direct Fetcher — no LLM synthesis.
Used for: show metrics for <service>
"""
from __future__ import annotations
from src.common.logger import get_logger

logger = get_logger()


def fetch_metrics(state: dict) -> dict | None:
    try:
        from src.integrations.metrics_provider import MetricsProvider
        from src.core.config import GCP_PROJECTS
        from src.graph.builders.direct_agent_graph import _resolve_namespace

        parsed    = state.get("parsed_input") or {}
        service   = parsed.get("service_name") or state.get("canonical_service_name") or ""
        namespace = _resolve_namespace(state)
        project   = GCP_PROJECTS[0] if GCP_PROJECTS else ""

        if not service or service == "unknown":
            return _finding("No service specified",
                            "Specify a service. Example: `show metrics for catalog-api`", "low")

        logger.info(f"[fetch_metrics] service={service} namespace={namespace}")
        mp = MetricsProvider(service=service, namespace=namespace, project_id=project)
        summary    = mp.get_health_summary(time_range="30m")
        structured = mp.get_structured_metrics()
        source  = summary.get("source") or structured.get("source") or "unknown"

        sections = []
        sections.append({"title": "Metric Summary", "type": "summary",
                          "content": summary.get("data") or "No metrics available.",
                          "collapsed": False})

        # Current values — iterate all keys the profile returned dynamically
        current = []
        breaches = []
        for key, pts in structured.items():
            if key == "source" or not isinstance(pts, list) or not pts:
                continue
            latest = pts[-1]
            val  = latest.get("value", 0)
            unit = latest.get("unit", "")
            current.append(f"{key.replace('_', ' ').title()}: {val:.1f} {unit}")
            # Anomaly: latest value > 2x median
            values = [p.get("value", 0) for p in pts]
            median = sorted(values)[len(values) // 2] if values else 0
            if median > 0 and val > median * 2:
                breaches.append(f"{key} spike: current {val:.1f} vs median {median:.1f} {unit}")

        if current:
            sections.append({"title": "Current Values", "type": "metrics",
                              "content": current, "collapsed": False})
        if breaches:
            sections.append({"title": "Anomalies", "type": "findings",
                              "content": [{"message": b, "count": 1} for b in breaches],
                              "collapsed": False, "severity": "warning"})

        # Raw (collapsed)
        sections.append({"title": f"Raw (source: {source})", "type": "raw",
                          "content": str(structured)[:3000], "collapsed": True})

        conf = "low" if not cpu_pts and not mem_pts else ("medium" if breaches else "high")
        next_checks = [
            f"`kubectl top pods -n {namespace} -l app={service}`",
            f"`kubectl describe hpa -n {namespace}`",
        ]
        summary_text = f"Metrics — {service} in {namespace} (source: {source})"
        return _finding(summary_text, sections, conf, next_checks)

    except Exception as e:
        logger.warning(f"[fetch_metrics] failed: {e}")
        return None


def _finding(summary: str, sections, confidence: str, next_checks: list = None) -> dict:
    return {
        "gcp_findings": {
            "issue": summary, "summary": summary,
            "suspected_root_cause": "", "confidence": confidence,
            "severity": "info", "evidence": [], "limitations": [],
            "agent": "gcp", "_query_type": "metrics",
            "_metrics_summary": {
                "summary": summary,
                "sections": sections if isinstance(sections, list) else [],
                "next_checks": next_checks or [],
            },
        }
    }
