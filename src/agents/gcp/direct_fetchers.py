"""
GCP Direct Fetcher — no LLM synthesis.
Used for: show gcp logs, show errors, show trace <id>
"""
from __future__ import annotations
from src.common.logger import get_logger

logger = get_logger()


def fetch_gcp_logs(state: dict) -> dict | None:
    """Fetch recent GCP logs for a service directly."""
    try:
        from src.integrations.gcp.gcp_logging import _query_logs, _format_entries, _build_time_filter
        from src.core.config import GCP_PROJECTS
        from src.graph.builders.direct_agent_graph import _resolve_namespace

        parsed    = state.get("parsed_input") or {}
        service   = parsed.get("service_name") or state.get("canonical_service_name") or ""
        namespace = _resolve_namespace(state)
        project   = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        raw       = (state.get("raw_input") or "").lower()

        # Use pre-resolved GCP context
        gcp_ctx = state.get("_gcp_context") or {}
        gcp_svc_names = gcp_ctx.get("gcp_service_names") or []
        namespace = gcp_ctx.get("namespace") or namespace

        if not project:
            return _finding("GCP project not configured", "Set GCP_PROJECTS in .env", "low")

        # Determine severity from query — only filter if user explicitly asks
        if "error" in raw or "critical" in raw:
            severity = "ERROR"
        elif "warn" in raw:
            severity = "WARNING"
        else:
            severity = "DEFAULT"  # all logs

        # Time window from parsed input or default 1h
        time_range = parsed.get("time_range") or "60m"
        incident_time = parsed.get("incident_time") or ""
        if incident_time:
            # Use explicit time window from parser
            end_time = parsed.get("incident_end_time") or ""
            if end_time:
                time_filter = f'timestamp>="{incident_time}" AND timestamp<="{end_time}"'
            else:
                time_filter = f'timestamp>="{incident_time}"'
        else:
            time_filter = _build_time_filter(time_range)

        # Build service filter
        k8s_name = gcp_ctx.get("k8s_name") or service
        svc_filter = ""
        if gcp_svc_names:
            name_conditions = " OR ".join(
                f'resource.labels.service_name="{n}"' for n in gcp_svc_names
            )
            svc_filter = f' AND ({name_conditions})'
        elif k8s_name and k8s_name != "unknown":
            svc_filter = f' AND resource.labels.pod_name:"{k8s_name}"'

        # Namespace filter
        ns_filter = ""
        if namespace and namespace != "unknown":
            ns_filter = f' AND resource.labels.namespace_name="{namespace}"'

        # Severity filter
        sev_filter = f" AND severity>={severity}" if severity != "DEFAULT" else ""

        log_filter = f"{time_filter}{sev_filter}{svc_filter}{ns_filter}"
        sev_label = severity if severity != "DEFAULT" else "ALL"
        logger.info(f"[fetch_gcp_logs] project={project} service={service} ns={namespace} severity>={sev_label} time={time_range}")

        entries = _query_logs(project, log_filter, limit=50)
        if entries and "error" in (entries[0] if entries else {}):
            return _finding("GCP log query failed", str(entries[0].get("error", "")), "low")

        formatted = _format_entries(entries) if entries else f"No {sev_label}+ logs found."

        # Categorise entries
        errors   = [e for e in entries if (e.get("severity") or "") in ("ERROR", "CRITICAL")]
        warnings = [e for e in entries if (e.get("severity") or "") == "WARNING"]

        sections = [
            {"title": f"Log Summary ({len(entries)} entries)", "type": "summary",
             "content": f"{len(errors)} errors, {len(warnings)} warnings in {time_range}",
             "collapsed": False},
        ]
        if errors:
            sections.append({
                "title": f"Errors ({len(errors)})", "type": "errors",
                "content": [{"message": (e.get("textPayload") or e.get("jsonPayload", {}).get("message") or str(e))[:120],
                              "count": 1} for e in errors[:10]],
                "collapsed": False, "severity": "error",
            })
        if warnings:
            sections.append({
                "title": f"Warnings ({len(warnings)})", "type": "warnings",
                "content": [{"message": (e.get("textPayload") or str(e))[:120], "count": 1}
                             for e in warnings[:5]],
                "collapsed": True, "severity": "warning",
            })
        sections.append({"title": "Raw Logs", "type": "raw",
                          "content": formatted[:5000], "collapsed": True})

        conf = "high" if entries else "low"
        svc_label = f" for {service}" if service and service != "unknown" else ""
        summary_text = f"GCP logs{svc_label}: {len(errors)} errors, {len(warnings)} warnings"
        next_checks = [
            "Check GCP Cloud Logging for full log stream",
            f"`gcloud logging read 'severity>=ERROR' --project={project} --limit=20`",
        ]
        return _finding(summary_text, sections, conf, next_checks)

    except Exception as e:
        logger.warning(f"[fetch_gcp_logs] failed: {e}")
        return None


def fetch_trace(state: dict) -> dict | None:
    """Fetch a specific GCP trace by ID."""
    try:
        import re
        from src.integrations.gcp.gcp_traces import get_trace_details
        from src.core.config import GCP_PROJECTS

        raw = state.get("raw_input") or ""
        m = re.search(r'\b([0-9a-f]{32})\b', raw, re.I)
        if not m:
            return _finding("No trace ID found",
                            "Provide a 32-char trace ID. Example: `show trace abc123...`", "low")

        trace_id = m.group(1)
        project  = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        logger.info(f"[fetch_trace] trace_id={trace_id}")

        details = get_trace_details(trace_id)
        spans   = details.get("spans") or []

        if not spans:
            return _finding(f"Trace {trace_id[:8]}... not found",
                            "Trace not found or expired.", "low")

        # ── Build enriched_trace for follow-up support ──
        try:
            from src.integrations.gcp.bigquery_logs import fetch_trace_logs
            from src.integrations.gcp.trace_enrichment import build_enriched_trace

            bq_logs = None
            try:
                bq_logs = fetch_trace_logs(trace_id, max_rows=500)
            except Exception:
                pass

            enriched = build_enriched_trace(
                trace_id=trace_id,
                spans=spans,
                bq_logs=bq_logs,
            )
            if enriched.get("success"):
                state["enriched_trace"] = enriched
                logger.info(f"[fetch_trace] enriched_trace stored: services={len(enriched.get('services_involved', []))}")
        except Exception as enrich_err:
            logger.debug(f"[fetch_trace] enrichment failed (non-critical): {enrich_err}")

        # Build service call chain
        chain = []
        seen  = set()
        for span in spans:
            svc = span.get("service") or ""
            if svc and svc not in seen:
                seen.add(svc)
                chain.append(svc)

        # Find slowest and failed spans
        slowest = sorted(spans, key=lambda s: s.get("duration_ms", 0), reverse=True)[:3]
        failed  = [s for s in spans if s.get("status", "ok").lower() not in ("ok", "")]

        sections = [
            {"title": "Service Call Chain", "type": "summary",
             "content": " → ".join(chain) if chain else "Unknown",
             "collapsed": False},
        ]
        if failed:
            sections.append({
                "title": f"Failed Spans ({len(failed)})", "type": "errors",
                "content": [{"message": f"{s.get('service','?')}/{s.get('operation','?')} — {s.get('status','')}",
                              "count": 1} for s in failed],
                "collapsed": False, "severity": "error",
            })
        if slowest:
            sections.append({
                "title": "Slowest Spans", "type": "summary",
                "content": [f"{s.get('service','?')}/{s.get('operation','?')}: {s.get('duration_ms',0):.0f}ms"
                             for s in slowest],
                "collapsed": False,
            })
        sections.append({"title": "Raw Trace", "type": "raw",
                          "content": str(details)[:3000], "collapsed": True})

        conf = "low" if failed else "high"
        summary_text = f"Trace {trace_id[:8]}...: {len(spans)} spans, {len(failed)} failed"
        return _finding(summary_text, sections, conf,
                        next_checks=["View full trace in GCP Cloud Trace console"])

    except Exception as e:
        logger.warning(f"[fetch_trace] failed: {e}")
        return None


def _finding(summary: str, sections, confidence: str, next_checks: list = None) -> dict:
    return {
        "gcp_findings": {
            "issue": summary, "summary": summary,
            "suspected_root_cause": "", "confidence": confidence,
            "severity": "info", "evidence": [], "limitations": [],
            "agent": "gcp", "_query_type": "gcp_direct",
            "_gcp_direct": {
                "summary": summary,
                "sections": sections if isinstance(sections, list) else [],
                "next_checks": next_checks or [],
            },
        }
    }
