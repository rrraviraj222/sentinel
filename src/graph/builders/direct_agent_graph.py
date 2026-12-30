"""
Direct Agent Graph
===================
Lightweight graph for direct domain queries.

Flow:
    run_agent → format_answer → END

Query type classification happens BEFORE the agent runs.
Each domain has a classifier that returns query_type.
The query_type determines which fetcher and formatter to use.

K8s query types:
    inventory     → list pods/deployments/services/HPAs
    events        → namespace events
    hpa           → HPA status
    logs          → pod logs
    investigation → full k8s_node (health analysis)

GCP query types:
    metrics       → CPU/memory/latency metrics
    logs          → error logs
    trace         → distributed trace
    inventory     → service list
    investigation → full gcp_node

Code query types:
    deployment    → deployment history
    diff          → MR diff
    mrs           → recent MRs
    search        → code search
    investigation → full code_node

Knowledge query types:
    topology      → dependency map
    runbook       → runbook/playbook
    blast_radius  → impact analysis
    history       → similar incidents
    investigation → full knowledge_node
"""
from __future__ import annotations

from langgraph.graph import StateGraph, END

from src.state.incident_state import IncidentState
from src.common.errors import safe_node
from src.common.logger import get_logger

logger = get_logger()

_DOMAIN_STATE_KEY = {
    "k8s":       "k8s_findings",
    "gcp":       "gcp_findings",
    "code":      "code_findings",
    "knowledge": "knowledge_findings",
}


# ── Query classification ──────────────────────────────────────────────────────

def _classify_query(domain: str, raw: str) -> dict:
    """Classify the query for the given domain. Returns {query_type, subtype, confidence}."""
    try:
        if domain == "k8s":
            from src.agents.k8s.query_classifier import classify
        elif domain == "gcp":
            from src.agents.gcp.query_classifier import classify
        elif domain == "code":
            from src.agents.code.query_classifier import classify
        else:
            from src.agents.knowledge.query_classifier import classify
        return classify(raw)
    except Exception as e:
        logger.warning(f"[query_classifier] domain={domain} failed: {e}")
        return {"query_type": "investigation", "subtype": "general", "confidence": 0.5}


from src.core.config import DEFAULT_NAMESPACE as _DEFAULT_NS


def _resolve_namespace(state: dict) -> str:
    """Single source of truth for namespace resolution across all K8s fetchers."""
    parsed = state.get("parsed_input") or {}
    ns_raw = parsed.get("namespace") or ""
    return (
        state.get("resolved_namespace")
        or state.get("active_namespace")
        or (state.get("conversation_context") or {}).get("last_namespace")
        or (ns_raw if ns_raw not in ("", "unknown") else "")
        or _DEFAULT_NS
        or ""
    )


# ── K8s fetchers ──────────────────────────────────────────────────────────────

def _fetch_k8s_inventory(state: IncidentState, subtype: str) -> dict:
    """List pods, deployments, services, nodes, or HPAs."""
    try:
        from src.integrations.kubernetes.kubernetes import _get_core, _get_apps, _ns

        parsed    = state.get("parsed_input") or {}
        namespace = _resolve_namespace(state)

        if subtype == "deployments":
            from src.integrations.kubernetes.kubernetes import _labels
            apps   = _get_apps()
            service_name = (parsed.get("service_name") or "").strip()
            items = []
            if service_name and service_name.lower() not in ("", "unknown", "all"):
                for label_sel in _labels(service_name):
                    try:
                        r = apps.list_namespaced_deployment(namespace=_ns(namespace), label_selector=label_sel)
                        if r.items:
                            items = r.items
                            break
                    except Exception:
                        continue
                if not items:
                    r = apps.list_namespaced_deployment(namespace=_ns(namespace))
                    prefix = service_name.lower()
                    items = [d for d in r.items if d.metadata.name.lower().startswith(prefix)]
                    if not items:
                        items = r.items
            else:
                result = apps.list_namespaced_deployment(namespace=_ns(namespace))
                items = result.items
            rows   = []
            for dep in items:
                name    = dep.metadata.name
                desired = dep.spec.replicas or 0
                ready   = dep.status.ready_replicas or 0
                avail   = dep.status.available_replicas or 0
                rows.append(f"  {name:<50} {ready}/{desired}  avail={avail}")
            svc_label = f" for {service_name}" if service_name and service_name.lower() not in ("", "unknown", "all") else ""
            header  = f"Deployments in {namespace}{svc_label} ({len(rows)} total)\n"
            header += f"  {'NAME':<50} READY  AVAILABLE\n  " + "-" * 65
            summary = header + "\n" + "\n".join(rows) if rows else f"No deployments found{svc_label} in {namespace}."
            issue   = f"{len(rows)} deployments in {namespace}{svc_label}"

        elif subtype == "services":
            from src.integrations.kubernetes.kubernetes import _labels
            core   = _get_core()
            service_name = (parsed.get("service_name") or "").strip()
            items = []
            if service_name and service_name.lower() not in ("", "unknown", "all"):
                for label_sel in _labels(service_name):
                    try:
                        r = core.list_namespaced_service(namespace=_ns(namespace), label_selector=label_sel)
                        if r.items:
                            items = r.items
                            break
                    except Exception:
                        continue
                if not items:
                    r = core.list_namespaced_service(namespace=_ns(namespace))
                    prefix = service_name.lower()
                    items = [s for s in r.items if s.metadata.name.lower().startswith(prefix)]
                    if not items:
                        items = r.items
            else:
                result = core.list_namespaced_service(namespace=_ns(namespace))
                items = result.items
            rows   = []
            for svc in items:
                name      = svc.metadata.name
                svc_type  = svc.spec.type or "ClusterIP"
                cluster_ip = svc.spec.cluster_ip or ""
                ports     = ",".join(
                    f"{p.port}/{p.protocol}" for p in (svc.spec.ports or [])
                )
                rows.append(f"  {name:<45} {svc_type:<12} {cluster_ip:<16} {ports}")
            svc_label = f" for {service_name}" if service_name and service_name.lower() not in ("", "unknown", "all") else ""
            header  = f"Services in {namespace}{svc_label} ({len(rows)} total)\n"
            header += f"  {'NAME':<45} {'TYPE':<12} {'CLUSTER-IP':<16} PORTS\n  " + "-" * 90
            summary = header + "\n" + "\n".join(rows) if rows else f"No services found{svc_label} in {namespace}."
            issue   = f"{len(rows)} services in {namespace}{svc_label}"

        elif subtype == "nodes":
            core   = _get_core()
            result = core.list_node()
            rows   = []
            for node in result.items:
                name   = node.metadata.name
                status = "Ready" if any(
                    c.type == "Ready" and c.status == "True"
                    for c in (node.status.conditions or [])
                ) else "NotReady"
                roles = ",".join(
                    k.replace("node-role.kubernetes.io/", "")
                    for k in (node.metadata.labels or {})
                    if k.startswith("node-role.kubernetes.io/")
                ) or "worker"
                rows.append(f"  {name:<50} {status:<10} {roles}")
            header  = f"Nodes ({len(rows)} total)\n"
            header += f"  {'NAME':<50} {'STATUS':<10} ROLES\n  " + "-" * 75
            summary = header + "\n" + "\n".join(rows) if rows else "No nodes found."
            issue   = f"{len(rows)} nodes"

        elif subtype == "hpa":
            return _fetch_k8s_hpa(state)

        else:
            # Default: pods — build structured sections
            core   = _get_core()
            service_name = (parsed.get("service_name") or "").strip()

            # If a specific service was requested, filter by label selector
            if service_name and service_name.lower() not in ("", "unknown", "all"):
                from src.integrations.kubernetes.kubernetes import _labels
                all_pods = []
                for label_sel in _labels(service_name):
                    try:
                        r = core.list_namespaced_pod(namespace=_ns(namespace), label_selector=label_sel)
                        if r.items:
                            all_pods = r.items
                            break
                    except Exception:
                        continue
                # Fallback: prefix match if label selectors found nothing
                if not all_pods:
                    r = core.list_namespaced_pod(namespace=_ns(namespace))
                    prefix = service_name.lower()
                    all_pods = [p for p in r.items if p.metadata.name.lower().startswith(prefix)]
                    if not all_pods:
                        all_pods = r.items  # give up filtering, show all
                result = type("R", (), {"items": all_pods})()
            else:
                result = core.list_namespaced_pod(namespace=_ns(namespace))

            # Determine filter from query (follow-up support)
            raw_lower = (state.get("raw_input") or "").lower()
            if any(k in raw_lower for k in ("unhealthy", "failing", "failed", "not ready", "not running")):
                pod_filter = "unhealthy"
            elif any(k in raw_lower for k in ("restart", "restarting", "crash")):
                pod_filter = "restarting"
            elif "all" in raw_lower:
                pod_filter = "all"
            else:
                pod_filter = "summary"  # default: smart summary only

            total     = len(result.items)
            running   = sum(1 for p in result.items if p.status.phase == "Running")
            pending   = sum(1 for p in result.items if p.status.phase == "Pending")
            failed    = sum(1 for p in result.items if p.status.phase == "Failed")
            succeeded = sum(1 for p in result.items if p.status.phase == "Succeeded")

            affected_pods   = []  # Failed or not-ready
            restarting_pods = []  # Running, all ready, restarts > 0
            all_pod_rows    = []

            for pod in result.items:
                name     = pod.metadata.name
                phase    = pod.status.phase or "Unknown"
                restarts = sum(cs.restart_count for cs in (pod.status.container_statuses or []))
                ready_c  = sum(1 for cs in (pod.status.container_statuses or []) if cs.ready)
                total_c  = len(pod.spec.containers or [])

                # Detect waiting reason (CrashLoopBackOff, OOMKilled, etc.)
                wait_reason = ""
                for cs in (pod.status.container_statuses or []):
                    if cs.state and cs.state.waiting and cs.state.waiting.reason:
                        wait_reason = cs.state.waiting.reason
                        break
                    if cs.last_state and cs.last_state.terminated and cs.last_state.terminated.reason:
                        wait_reason = cs.last_state.terminated.reason

                is_affected = (
                    phase == "Failed"
                    or phase == "Pending"
                    or (phase == "Running" and ready_c < total_c)
                    or (phase == "Running" and restarts >= 5)
                    or bool(wait_reason and wait_reason in (
                        "CrashLoopBackOff", "CreateContainerError",
                        "ImagePullBackOff", "ErrImagePull", "OOMKilling",
                    ))
                )
                is_restarting = (
                    phase == "Running"
                    and ready_c == total_c
                    and 0 < restarts < 5
                    and not is_affected
                )

                entry = {
                    "name": name, "phase": phase,
                    "ready": f"{ready_c}/{total_c}",
                    "restarts": restarts,
                    "reason": wait_reason,
                }
                if is_affected:
                    affected_pods.append(entry)
                elif is_restarting:
                    restarting_pods.append(entry)

                if phase != "Succeeded":  # exclude completed jobs from full table
                    all_pod_rows.append(
                        f"  {name:<55} {phase:<12} {ready_c}/{total_c}  restarts={restarts}"
                        + (f"  [{wait_reason}]" if wait_reason else "")
                    )

            issue = (
                f"{total} pods in {namespace}: "
                f"{running} running, {pending} pending, "
                f"{failed} failed, {len(affected_pods)} affected"
            )

            # Build the plain-text summary (always shown)
            summary_lines = [
                f"Pods — {namespace}",
                f"  Total:      {total}",
                f"  Running:    {running}",
                f"  Succeeded:  {succeeded}  (completed jobs)",
                f"  Pending:    {pending}",
                f"  Failed:     {failed}",
                f"  Affected:   {len(affected_pods)}",
                f"  Restarting: {len(restarting_pods)}  (running, restarts 1–4)",
            ]
            summary = "\n".join(summary_lines)

            # Build full-table text (used in expander)
            full_table_lines = [
                f"All Running Pods ({len(all_pod_rows)} shown, {succeeded} Succeeded hidden)",
                f"  {'NAME':<55} {'STATUS':<12} READY  RESTARTS",
                "  " + "-" * 95,
            ] + all_pod_rows
            full_table = "\n".join(full_table_lines)

            # Store structured sections in the finding for the UI renderer
            return {
                "k8s_findings": {
                    "issue":                issue,
                    "summary":              summary,
                    "suspected_root_cause": "",
                    "confidence":           "high",
                    "severity":             "info",
                    "evidence":             [],
                    "limitations":          [],
                    "agent":                "k8s",
                    "_query_type":          "pod_inventory",
                    "_pod_inventory": {
                        "namespace":      namespace,
                        "total":          total,
                        "running":        running,
                        "succeeded":      succeeded,
                        "pending":        pending,
                        "failed":         failed,
                        "affected":       affected_pods,
                        "restarting":     restarting_pods,
                        "full_table":     full_table,
                        "pod_filter":     pod_filter,
                    },
                }
            }

        logger.info(f"[k8s_inventory] subtype={subtype} namespace={namespace}")
        return _k8s_finding(issue, summary, "high", "info")

    except Exception as e:
        logger.warning(f"[k8s_inventory] failed: {e}")
        return {}


# Known sidecar/infrastructure container name prefixes — never fetch logs from these
_SIDECAR_PREFIXES = (
    "linkerd", "istio", "envoy", "proxy", "init",
    "sidecar", "fluentd", "filebeat", "datadog", "vault-agent",
)


def _format_log_lines(raw_logs: str) -> str:
    """
    Parse structured JSON log lines into readable text.
    Handles both JSON-per-line and plain text logs.
    """
    import json as _json
    lines = raw_logs.strip().split("\n")
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                obj = _json.loads(line)
                ts      = obj.get("date") or obj.get("timestamp") or obj.get("time") or ""
                level   = obj.get("level") or obj.get("severity") or "INFO"
                message = obj.get("message") or obj.get("msg") or ""
                logger  = obj.get("logger") or obj.get("logger_name") or ""
                # Shorten logger to last component
                if logger and "." in logger:
                    logger = logger.rsplit(".", 1)[-1]
                ts_short = str(ts)[11:23] if len(str(ts)) > 11 else str(ts)  # HH:MM:SS.mmm
                level_pad = f"{level:<5}"
                logger_part = f" [{logger}]" if logger else ""
                out.append(f"{ts_short} {level_pad}{logger_part} {message}")
            except Exception:
                out.append(line)
        else:
            out.append(line)
    return "\n".join(out)


def _classify_containers(containers: list[str]) -> tuple[list[str], list[str]]:
    """Split container names into (app_containers, sidecar_containers)."""
    app, sidecars = [], []
    for c in containers:
        if any(c.lower().startswith(p) for p in _SIDECAR_PREFIXES):
            sidecars.append(c)
        else:
            app.append(c)
    return app, sidecars


def _fetch_k8s_logs(state: IncidentState) -> dict:
    """Fetch pod logs. Auto-selects app container, disambiguates multi-container pods."""
    import re
    try:
        from src.integrations.kubernetes.kubernetes import get_pod_logs, get_previous_pod_logs, _get_core, _ns

        raw      = (state.get("raw_input") or "").strip()
        parsed   = state.get("parsed_input") or {}
        namespace = _resolve_namespace(state)

        # Extract pod name
        pod_name = ""
        m = re.search(r'(?:logs?\s+for|for\s+pod)\s+([\w][\w.-]+)', raw, re.IGNORECASE)
        if m:
            pod_name = m.group(1).strip()
        if not pod_name:
            svc = parsed.get("service_name") or ""
            if svc and svc not in ("unknown", "") and len(svc) > 8:
                pod_name = svc
        if not pod_name:
            pod_name = (state.get("conversation_context") or {}).get("last_selected_pod") or ""

        logger.info(f"[_fetch_k8s_logs] pod={pod_name!r} namespace={namespace!r} raw={raw[:60]!r}")

        if not pod_name:
            return _k8s_finding(
                "No pod name found",
                "Could not extract pod name. Try: `show logs for <pod-name>`",
                "low", "warning",
            )

        previous = any(k in raw.lower() for k in ("previous", "crash logs", "before restart"))

        # Check if user specified a container explicitly
        explicit_container = ""
        cm = re.search(r'container\s+([\w-]+)', raw, re.IGNORECASE)
        if cm:
            cval = cm.group(1).strip()
            # Handle numeric selection: "container 1" → pick from available_containers
            conv_ctx = state.get("conversation_context") or {}
            available = conv_ctx.get("available_containers") or []
            if cval.isdigit() and available:
                idx = int(cval) - 1
                explicit_container = available[idx] if 0 <= idx < len(available) else cval
            else:
                explicit_container = cval
            # If pod_name not in query, resolve from context
            if not pod_name and conv_ctx.get("last_selected_pod"):
                pod_name = conv_ctx["last_selected_pod"]

        # Fetch pod spec to get container list
        try:
            pod_obj    = _get_core().read_namespaced_pod(name=pod_name, namespace=_ns(namespace))
            all_containers = [c.name for c in (pod_obj.spec.containers or [])]
        except Exception as e:
            err_str = str(e)
            if "401" in err_str or "Unauthorized" in err_str:
                clean = "K8s cluster authentication expired. Please refresh your credentials."
            elif "403" in err_str or "Forbidden" in err_str:
                clean = f"K8s access denied for pod `{pod_name}` in `{namespace}`."
            elif "404" in err_str or "not found" in err_str.lower():
                clean = f"Pod `{pod_name}` not found in namespace `{namespace}`."
            else:
                clean = f"Could not reach K8s cluster: {err_str[:120]}"
            logger.warning(f"[_fetch_k8s_logs] pod spec fetch failed: {err_str[:200]}")
            return _k8s_finding("K8s connection error", clean, "low", "warning")

        app_containers, sidecars = _classify_containers(all_containers)
        logger.info(f"[_fetch_k8s_logs] all={all_containers} app={app_containers} sidecars={sidecars}")

        # Resolve which container to use
        if explicit_container:
            container = explicit_container
        elif len(app_containers) == 1:
            container = app_containers[0]
        elif len(app_containers) > 1:
            # Multiple app containers — ask user to choose
            container_list = "\n".join(f"  {i}. {c}" for i, c in enumerate(app_containers, 1))
            summary = (
                f"Pod `{pod_name}` has multiple application containers:\n\n"
                f"{container_list}\n\n"
                f"Which container logs would you like?\n"
                f"Say: `show logs for {pod_name} container buypredictor`"
            )
            # Store context so follow-up can resolve pod + container
            try:
                import streamlit as st
                ctx = st.session_state.get("conversation_context") or {}
                ctx["last_selected_pod"] = pod_name
                ctx["last_namespace"] = _ns(namespace)
                ctx["available_containers"] = app_containers
                st.session_state["conversation_context"] = ctx
            except Exception:
                pass
            return _k8s_finding(
                f"Multiple containers in {pod_name}",
                summary, "medium", "info",
            )
        elif all_containers:
            # All containers are sidecars — pick first anyway
            container = all_containers[0]
        else:
            container = ""

        # Fetch logs
        if previous:
            logs = get_previous_pod_logs.func(pod_name, namespace=_ns(namespace), container=container, tail_lines=150)
            label = f"Previous crash logs — {pod_name} [{container}]"
        else:
            logs = get_pod_logs.func(pod_name, namespace=_ns(namespace), container=container, tail_lines=150)
            label = f"Logs — {pod_name} [{container}]"

        if not logs or not logs.strip():
            logs = f"No logs available for pod {pod_name} container {container} in {namespace}."
            return _k8s_finding(f"Logs — {pod_name} [{container}]", logs, "low", "info")

        # Run log intelligence pipeline
        from src.intelligence.logs.summarizer import summarize_logs
        log_summary = summarize_logs(
            raw_text=logs,
            pod_name=pod_name,
            container=container,
            namespace=namespace,
        )
        logger.info(
            f"[k8s_logs] pod={pod_name} container={container} namespace={namespace} "
            f"lines={log_summary.total_lines} unique={log_summary.unique_lines} "
            f"health={log_summary.health_label}"
        )
        finding = _k8s_finding(label, log_summary.formatted_logs or logs, "high", "info")
        finding["k8s_findings"]["_query_type"] = "log_summary"
        finding["k8s_findings"]["_log_summary"] = {
            "pod_name":     pod_name,
            "container":    container,
            "namespace":    namespace,
            "total_lines":  log_summary.total_lines,
            "unique_lines": log_summary.unique_lines,
            "counts":       log_summary.counts,
            "health":       log_summary.health_label,
            "findings": [
                {"category": f.category, "message": f.message,
                 "count": f.count, "severity": f.severity}
                for f in log_summary.findings
            ],
            "top_errors": [
                {"message": e.message, "count": e.count,
                 "logger": e.logger, "ts": e.first_ts,
                 "stacktrace": e.stacktrace_lines[:5]}
                for e in log_summary.top_errors
            ],
            "top_warnings": [
                {"message": w.message, "count": w.count, "logger": w.logger}
                for w in log_summary.top_warnings
            ],
            "raw_logs":       log_summary.raw_logs,
            "formatted_logs": log_summary.formatted_logs,
        }
        return finding

    except Exception as e:
        err_str = str(e)
        if "401" in err_str or "Unauthorized" in err_str:
            clean = "K8s cluster authentication expired. Please refresh your credentials."
        elif "403" in err_str or "Forbidden" in err_str:
            clean = f"K8s access denied for pod `{pod_name}` in `{namespace}`."
        elif "404" in err_str or "not found" in err_str.lower():
            clean = f"Pod `{pod_name}` not found in namespace `{namespace}`."
        else:
            clean = f"Unable to fetch logs: {err_str[:120]}"
        logger.warning(f"[k8s_logs] failed: {err_str[:200]}")
        return _k8s_finding("Log fetch failed", clean, "low", "warning")


def _fetch_k8s_events(state: IncidentState) -> dict:
    """Fetch recent K8s events for a namespace — structured for UI rendering."""
    try:
        from src.integrations.kubernetes.kubernetes import _get_core, _ns

        namespace = _resolve_namespace(state)
        parsed = state.get("parsed_input") or {}
        service_name = (parsed.get("service_name") or "").strip()
        core   = _get_core()

        # If a specific service is requested, filter events by involvedObject name prefix
        field_selector = ""
        if service_name and service_name.lower() not in ("", "unknown", "all"):
            field_selector = f"involvedObject.name={service_name}"

        kwargs = {"namespace": _ns(namespace), "limit": 100}
        if field_selector:
            kwargs["field_selector"] = field_selector

        result = core.list_namespaced_event(**kwargs)

        # If field_selector returned nothing, fall back to prefix filtering
        if not result.items and service_name and service_name.lower() not in ("", "unknown", "all"):
            result = core.list_namespaced_event(namespace=_ns(namespace), limit=100)
            prefix = service_name.lower()
            result.items = [
                ev for ev in result.items
                if (ev.involved_object.name or "").lower().startswith(prefix)
            ]

        events = sorted(
            result.items,
            key=lambda e: str(e.last_timestamp or ""),
            reverse=True,
        )

        # Classify events by severity
        _WARNING_REASONS = {
            "Unhealthy", "BackOff", "Failed", "FailedMount", "FailedScheduling",
            "FailedGetResourceMetric", "OOMKilling", "Evicted", "NodeNotReady",
            "CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull",
        }
        _INFO_REASONS = {"IssuedLeafCertificate", "Pulled", "Created", "Started", "Scheduled"}

        critical_events = []
        warning_events  = []
        info_events     = []

        for ev in events[:50]:
            ts     = str(ev.last_timestamp or "")[:19].replace("T", " ")
            reason = ev.reason or ""
            obj    = f"{ev.involved_object.kind}/{ev.involved_object.name}" if ev.involved_object else ""
            msg    = (ev.message or "")[:120]
            count  = ev.count or 1
            entry  = {"ts": ts, "reason": reason, "object": obj, "message": msg, "count": count}

            ev_type = (ev.type or "").lower()
            if ev_type == "warning" or reason in _WARNING_REASONS:
                if count >= 100 or reason in ("OOMKilling", "CrashLoopBackOff", "Evicted"):
                    critical_events.append(entry)
                else:
                    warning_events.append(entry)
            else:
                info_events.append(entry)

        issue = f"{len(events[:50])} events in {namespace}: {len(critical_events)} critical, {len(warning_events)} warnings"
        health = "critical" if critical_events else ("warning" if warning_events else "healthy")
        conf   = "high" if health == "healthy" else ("medium" if health == "warning" else "low")

        logger.info(f"[k8s_events] namespace={namespace} total={len(events)} critical={len(critical_events)} warnings={len(warning_events)}")

        finding = _k8s_finding(issue, issue, conf, "info")
        finding["k8s_findings"]["_query_type"] = "event_summary"
        finding["k8s_findings"]["_event_summary"] = {
            "namespace":       namespace,
            "total":           len(events[:50]),
            "health":          health,
            "critical_events": critical_events,
            "warning_events":  warning_events,
            "info_events":     info_events[:20],
        }
        return finding

    except Exception as e:
        logger.warning(f"[k8s_events] failed: {e}")
        return {}


def _fetch_k8s_hpa(state: IncidentState) -> dict:
    """Fetch HPA status for a namespace."""
    try:
        from src.integrations.kubernetes.kubernetes import _get_apps, _ns

        parsed    = state.get("parsed_input") or {}
        namespace = _resolve_namespace(state)
        service_name = (parsed.get("service_name") or "").strip()
        # HPA is in autoscaling/v2 or v1
        try:
            from kubernetes import client as k8s_client
            autoscaling = k8s_client.AutoscalingV2Api()
            result = autoscaling.list_namespaced_horizontal_pod_autoscaler(
                namespace=_ns(namespace)
            )
        except Exception:
            result = type("R", (), {"items": []})()

        items = result.items
        # Filter by service name if specified
        if service_name and service_name.lower() not in ("", "unknown", "all"):
            prefix = service_name.lower()
            items = [
                h for h in items
                if h.metadata.name.lower().startswith(prefix)
                or (h.spec.scale_target_ref and (h.spec.scale_target_ref.name or "").lower().startswith(prefix))
            ]

        rows = []
        for hpa in items:
            name    = hpa.metadata.name
            min_r   = hpa.spec.min_replicas or 1
            max_r   = hpa.spec.max_replicas or 0
            current = hpa.status.current_replicas or 0
            desired = hpa.status.desired_replicas or 0
            rows.append(f"  {name:<45} {current}/{desired}  min={min_r} max={max_r}")

        svc_label = f" for {service_name}" if service_name and service_name.lower() not in ("", "unknown", "all") else ""
        header  = f"HPAs in {namespace}{svc_label} ({len(rows)} total)\n"
        header += f"  {'NAME':<45} CURRENT/DESIRED  MIN  MAX\n  " + "-" * 70
        summary = header + "\n" + "\n".join(rows) if rows else f"No HPAs found{svc_label} in {namespace}."
        issue   = f"{len(rows)} HPAs in {namespace}{svc_label}"

        logger.info(f"[k8s_hpa] namespace={namespace} service={service_name} count={len(rows)}")
        return _k8s_finding(issue, summary, "high", "info")
    except Exception as e:
        logger.warning(f"[k8s_hpa] failed: {e}")
        return {}


def _k8s_finding(issue: str, summary: str, confidence: str, severity: str) -> dict:
    return {
        "k8s_findings": {
            "issue":                issue,
            "summary":              summary,
            "suspected_root_cause": "",
            "confidence":           confidence,
            "severity":             severity,
            "evidence":             [{"signal_type": "unknown", "summary": summary[:300], "service": ""}],
            "limitations":          [],
            "agent":                "k8s",
            "_query_type":          "inventory",   # flag for formatter
        }
    }


# ── Code context resolution ───────────────────────────────────────────────────

def _resolve_code_context(state: dict) -> dict:
    """
    Resolve all GitLab context needed by code tools/fetchers:
      - gitlab_name: the name registered in the service map (e.g. 'planoutcomereporting')
      - repo_url: full GitLab repo URL
      - branch: default branch
      - time_window: ISO start/end for filtering MRs around an incident

    Called once in classify_node. Result stored in state['_code_context'].
    """
    parsed = state.get("parsed_input") or {}
    service = parsed.get("service_name") or state.get("canonical_service_name") or ""
    if not service or service == "unknown":
        return {}

    ctx = {"canonical_service": service}

    try:
        from src.integrations.gitlab.gitlab import get_repo_for_service, _auto_discover_if_missing

        # Try direct lookup first
        config = get_repo_for_service(service)

        # Fallback: try registry's gitlab_service name
        if not config:
            try:
                from src.pipeline.service_registry import _load
                registry = _load()
                for ns_data in registry.values():
                    svcs = ns_data.get("services", {}) if isinstance(ns_data, dict) else {}
                    entry = svcs.get(service)
                    if entry and entry.get("gitlab_service"):
                        gitlab_svc = entry["gitlab_service"]
                        config = get_repo_for_service(gitlab_svc)
                        if config:
                            ctx["gitlab_name"] = gitlab_svc
                            break
            except Exception:
                pass

        # Fallback: auto-discover from GitLab group
        if not config:
            config = _auto_discover_if_missing(service)

        if config:
            ctx["gitlab_name"] = ctx.get("gitlab_name") or service
            ctx["repo_url"] = config.get("repo_url", "")
            ctx["branch"] = config.get("branch", "main")
        else:
            ctx["gitlab_name"] = service

    except Exception as e:
        logger.warning(f"[_resolve_code_context] gitlab resolution failed: {e}")
        ctx["gitlab_name"] = service

    # Time window for MR filtering
    tw = state.get("active_time_range") or {}
    incident_time = tw.get("incident_time") or parsed.get("incident_time") or ""
    incident_end_time = parsed.get("incident_end_time") or ""
    if incident_time:
        ctx["incident_time"] = incident_time
    if incident_end_time:
        ctx["incident_end_time"] = incident_end_time

    logger.info(f"[_resolve_code_context] service={service} -> gitlab_name={ctx.get('gitlab_name')} repo={ctx.get('repo_url', '')[:60]}")
    return ctx


def _resolve_gcp_context(state: dict) -> dict:
    """
    Resolve GCP context needed by GCP tools/fetchers:
      - gcp_service_names: list of GCP resource names (e.g. ['order-service-production'])
      - namespace: for resource.labels.namespace_name filter
      - time_range: from parsed input

    Called once in classify_node. Result stored in state['_gcp_context'].
    """
    parsed = state.get("parsed_input") or {}
    service = parsed.get("service_name") or state.get("canonical_service_name") or ""
    if not service or service == "unknown":
        return {}

    ctx = {"canonical_service": service}

    # Resolve GCP service names from registry
    try:
        from src.pipeline.service_registry import _load
        registry = _load()
        for ns_data in registry.values():
            svcs = ns_data.get("services", {}) if isinstance(ns_data, dict) else {}
            entry = svcs.get(service)
            if entry:
                gcp_names = entry.get("gcp") or []
                if gcp_names:
                    ctx["gcp_service_names"] = gcp_names
                ctx["namespace"] = entry.get("namespace") or ""
                break
    except Exception:
        pass

    # Namespace fallback
    if not ctx.get("namespace"):
        from src.core.config import DEFAULT_NAMESPACE as _NS
        ctx["namespace"] = _resolve_namespace(state) or _NS or ""

    # Time window
    ctx["time_range"] = parsed.get("time_range") or "60m"
    if parsed.get("incident_time"):
        ctx["incident_time"] = parsed["incident_time"]
    if parsed.get("incident_end_time"):
        ctx["incident_end_time"] = parsed["incident_end_time"]

    logger.info(f"[_resolve_gcp_context] service={service} -> gcp_names={ctx.get('gcp_service_names')} ns={ctx.get('namespace')}")
    return ctx


# ── Graph nodes ───────────────────────────────────────────────────────────────

from src.common.timing import timed_node


@timed_node("classify")
def _classify_node(state: IncidentState) -> dict:
    """
    Node 1: Classify domain + complexity.
    Sets _query_classification in state for downstream nodes.
    For code domain, also resolves gitlab context (repo_url, branch, gitlab_name).
    """
    domain = state.get("target_domain") or state.get("router_classified_domain") or "knowledge"
    raw = (state.get("raw_input") or "").strip()

    complexity = _classify_complexity(domain, raw, state=state)

    classification = {
        "query_type": complexity,
        "subtype": "general",
        "confidence": 0.9,
        "domain": domain,
    }

    result = {"_query_classification": classification}

    # Resolve code context once for all downstream code paths
    if domain == "code":
        code_ctx = _resolve_code_context(state)
        if code_ctx:
            result["_code_context"] = code_ctx

    # Resolve GCP context once for all downstream GCP paths
    if domain == "gcp":
        gcp_ctx = _resolve_gcp_context(state)
        if gcp_ctx:
            result["_gcp_context"] = gcp_ctx

    logger.info(f"[classify_node] domain={domain} complexity={complexity} query={raw[:60]!r}")
    return result


def _route_complexity(state: IncidentState) -> str:
    """Conditional edge: route to simple_fetch or run_subagent based on complexity."""
    classification = state.get("_query_classification") or {}
    return "simple_fetch" if classification.get("query_type") == "simple" else "run_subagent"


@timed_node("simple_fetch")
def _simple_fetch_node(state: IncidentState) -> dict:
    """
    Node 2a: Fast direct fetchers for simple queries. No LLM.
    If fetcher returns nothing, sets _needs_agentic flag for fallback.
    """
    domain = (state.get("_query_classification") or {}).get("domain") or state.get("target_domain") or "knowledge"
    raw = (state.get("raw_input") or "").strip()

    result = _run_simple_path(domain, state, raw)
    if result:
        result["_query_classification"] = state.get("_query_classification")
        return result

    # Simple path returned nothing — signal that we need agentic fallback
    # fix #4: update query_type to agentic so _format_answer_node picks the right formatter
    logger.info(f"[simple_fetch_node] empty result, flagging for agentic fallback")
    updated_classification = dict(state.get("_query_classification") or {})
    updated_classification["query_type"] = "agentic"
    return {"_simple_fetch_empty": True, "_query_classification": updated_classification}


def _route_after_simple(state: IncidentState) -> str:
    """Conditional edge: if simple fetch was empty, fall through to run_subagent."""
    if state.get("_simple_fetch_empty"):
        return "run_subagent"
    return "format_answer"


def _pre_register_gitlab_urls(raw: str) -> list[str]:
    """Extract GitLab repo URLs from the query and register them before the ReAct loop.
    Fetches the correct default branch from GitLab API so tree calls don't 404.
    Returns list of service names that were registered."""
    import re
    registered = []
    urls = re.findall(r'https://gitlab\.com/[\w./-]+', raw)
    if not urls:
        return registered
    try:
        from src.integrations.gitlab.gitlab import (
            get_repo_for_service, add_service_repo, _get_project_id, _gitlab_headers,
        )
        import requests
        for url in urls:
            # Skip MR URLs — those are handled by fetch_gitlab_url
            if '/merge_requests/' in url:
                continue
            slug = url.rstrip('/').rsplit('/', 1)[-1]
            if not slug:
                continue
            existing = get_repo_for_service(slug)
            if not existing:
                # Fetch default branch from GitLab API
                branch = "main"
                try:
                    project_id = _get_project_id(url)
                    resp = requests.get(
                        f"https://gitlab.com/api/v4/projects/{project_id}",
                        headers=_gitlab_headers(url), timeout=10,
                    )
                    if resp.status_code == 200:
                        branch = resp.json().get("default_branch", "main") or "main"
                except Exception:
                    pass
                add_service_repo(slug, url, branch=branch)
                logger.info(f"[pre_register] auto-registered {slug} -> {url} (branch={branch})")
                registered.append(slug)
    except Exception as e:
        logger.warning(f"[pre_register] failed: {e}")
    return registered


@timed_node("run_subagent")
def _run_subagent_node(state: IncidentState) -> dict:
    """
    Node 2b: Run first domain subagent. Stores answer in _agent_answers list
    for the reviewer loop.
    """
    from src.agents.subagent import run_subagent

    classification = state.get("_query_classification") or {}
    domain = classification.get("domain") or state.get("target_domain") or "knowledge"
    raw = (state.get("raw_input") or "").strip()
    parsed = state.get("parsed_input") or {}
    service = parsed.get("service_name") or state.get("canonical_service_name") or ""
    namespace = _resolve_namespace(state)

    # Use refined domain from inner router only when confidence is high enough
    effective_domain = domain
    last_route = _classify_complexity._last_route
    if last_route and last_route.domain in ("k8s", "gcp", "prometheus", "code", "knowledge"):
        inner_domain = last_route.domain
        inner_confidence = getattr(last_route, "confidence", 0.9)
        if inner_domain != domain and inner_confidence >= 0.90:
            effective_domain = inner_domain
            logger.info(f"[run_subagent_node] domain_router override: {domain} -> {effective_domain} (confidence={inner_confidence:.2f})")
        elif inner_domain != domain:
            logger.info(f"[run_subagent_node] domain_router suggested {inner_domain} but confidence={inner_confidence:.2f} < 0.90 -- keeping outer domain={domain}")

    if effective_domain == "code":
        _pre_register_gitlab_urls(raw)

    tools, system_prompt = _get_domain_tools(effective_domain)
    if not tools:
        return _run_full_agent_fallback(domain, state, classification)

    # Inject resolved code context into system prompt so LLM uses correct gitlab name
    if effective_domain == "code":
        code_ctx = state.get("_code_context") or {}
        if code_ctx.get("gitlab_name") and code_ctx["gitlab_name"] != service:
            system_prompt += (
                f"\n\nIMPORTANT: The service '{service}' is registered in GitLab as '{code_ctx['gitlab_name']}'. "
                f"Always use '{code_ctx['gitlab_name']}' as the service_name parameter when calling tools."
            )
            if code_ctx.get("repo_url"):
                system_prompt += f"\nRepo URL: {code_ctx['repo_url']}"

    max_iter = 8 if effective_domain == "code" else 5
    logger.info(f"[run_subagent_node] domain={effective_domain} service={service}")

    try:
        result = run_subagent(
            domain=effective_domain,
            query=raw,
            service_name=service,
            namespace=namespace,
            tools=tools,
            system_prompt=system_prompt,
            max_iterations=max_iter,
            state=state,
        )
    except Exception as e:
        logger.warning(f"[run_subagent_node] failed: {e}")
        return _run_full_agent_fallback(domain, state, classification)

    logger.info(f"[run_subagent_node] done domain={effective_domain} iterations={result.iterations} tools={result.tools_called}")

    agent_answers = [{"domain": effective_domain, "answer": result.answer, "tools_called": result.tools_called}]

    # If trace was analyzed via subagent, build enriched_trace for follow-up support
    enriched_trace_update = {}
    if any("trace" in (t or "").lower() for t in result.tools_called):
        try:
            import re
            trace_match = re.search(r'\b([0-9a-f]{32})\b', raw, re.I)
            if trace_match:
                from src.integrations.gcp.bigquery_logs import fetch_trace_logs
                from src.integrations.gcp.trace_enrichment import build_enriched_trace

                _tid = trace_match.group(1)
                # Check if enriched_trace already populated (e.g. by fetch_trace simple path)
                if not (state.get("enriched_trace") or {}).get("success"):
                    # Use BQ logs only — avoid second Cloud Trace API call (already called by tool)
                    _bq_logs = None
                    try:
                        _bq_logs = fetch_trace_logs(_tid, max_rows=500)
                    except Exception:
                        pass
                    if _bq_logs:
                        _enriched = build_enriched_trace(trace_id=_tid, spans=[], bq_logs=_bq_logs)
                        # Even without spans, BQ logs give us services, timestamps, errors
                        if _enriched.get("total_bq_logs", 0) > 0:
                            _enriched["success"] = True  # BQ-only enrichment is still useful
                            enriched_trace_update = {"enriched_trace": _enriched}
                            logger.info(f"[run_subagent_node] enriched_trace built (BQ-only) for {_tid[:12]}")
        except Exception as _et:
            logger.debug(f"[run_subagent_node] enriched_trace build failed: {_et}")

    finding_key = _DOMAIN_STATE_KEY.get(domain, "knowledge_findings")
    result_dict = {
        finding_key: {
            "issue": raw[:100],
            "summary": result.answer,
            "suspected_root_cause": "",
            "confidence": "high" if result.iterations > 1 else "medium",
            "severity": "info",
            "evidence": [{"tool": t, "iteration": i + 1} for i, t in enumerate(result.tools_called)],
            "limitations": [],
            "agent": domain,
            "_query_type": "agentic",
            "_agentic_result": {
                "answer": result.answer,
                "tools_called": list(result.tools_called),
                "iterations": result.iterations,
                "escalated_to": None,
            },
        },
        "_query_classification": classification,
        "_agent_answers": agent_answers,
        "_all_tools_called": list(result.tools_called),
    }
    result_dict.update(enriched_trace_update)
    return result_dict


def _route_after_subagent(state: IncidentState) -> str:
    """Always go to reviewer after first subagent run."""
    return "review"


_MAX_AGENT_ROUNDS = 3  # reviewer can spin up at most this many total subagent calls


@timed_node("review")
def _review_node(state: IncidentState) -> dict:
    """
    fix #2: reviewer only grades — it decides next_domain and stores it in state.
    Dispatching the next subagent is done by _dispatch_node, keeping concerns separate.
    """
    from src.agents.subagent import review_answers

    raw = (state.get("raw_input") or "").strip()
    agent_answers = list(state.get("_agent_answers") or [])
    all_tools_called = list(state.get("_all_tools_called") or [])

    if len(agent_answers) >= _MAX_AGENT_ROUNDS:
        logger.info(f"[review_node] budget exhausted ({_MAX_AGENT_ROUNDS} rounds), finalizing")
        return {"_review_verdict": "done", "_next_agent_domain": None,
                "_agent_answers": agent_answers, "_all_tools_called": all_tools_called}

    verdict = review_answers(raw, agent_answers)
    logger.info(f"[review_node] verdict={verdict['verdict']} next={verdict.get('next_domain')} reason={verdict['reason'][:80]}")

    # Deterministic guard: block retry of failed domains, or same-domain with no new reason
    failed_domains = {a["domain"] for a in agent_answers if "[Agent failed]" in (a.get("answer") or "")}
    if verdict.get("next_domain") in failed_domains:
        logger.info(f"[review_node] blocking retry of failed domain={verdict.get('next_domain')}, forcing done")
        return {"_review_verdict": "done", "_next_agent_domain": None,
                "_agent_answers": agent_answers, "_all_tools_called": all_tools_called}

    if verdict["verdict"] != "need_domain" or not verdict.get("next_domain"):
        return {"_review_verdict": "done", "_next_agent_domain": None,
                "_agent_answers": agent_answers, "_all_tools_called": all_tools_called}

    # Store what the reviewer decided — dispatch node will run the subagent
    return {
        "_review_verdict": "need_domain",
        "_next_agent_domain": verdict["next_domain"],
        "_next_agent_reason": verdict["reason"],
        "_next_agent_same_domain": verdict.get("same_domain", False),
        "_agent_answers": agent_answers,
        "_all_tools_called": all_tools_called,
    }


@timed_node("dispatch")
def _dispatch_node(state: IncidentState) -> dict:
    """
    Runs the subagent the reviewer requested.
    Handles two cases:
      - new domain: fresh subagent with prior context injected
      - same domain retry: focused continuation pass with exactly what was missing
    """
    from src.agents.subagent import run_subagent

    raw = (state.get("raw_input") or "").strip()
    next_domain = state.get("_next_agent_domain") or ""
    reason = state.get("_next_agent_reason") or "additional data needed"
    same_domain = state.get("_next_agent_same_domain", False)
    agent_answers = list(state.get("_agent_answers") or [])
    all_tools_called = list(state.get("_all_tools_called") or [])
    parsed = state.get("parsed_input") or {}
    service = parsed.get("service_name") or state.get("canonical_service_name") or ""
    namespace = _resolve_namespace(state)

    if not next_domain:
        return {"_review_verdict": "done", "_agent_answers": agent_answers, "_all_tools_called": all_tools_called}

    # Cap same-domain retries at 1 — prevent infinite loop if reviewer keeps asking for same domain
    same_domain_retries = sum(1 for a in agent_answers if a["domain"] == next_domain)
    if same_domain and same_domain_retries >= 2:
        logger.info(f"[dispatch_node] same-domain retry cap reached for {next_domain}, finalizing")
        return {"_review_verdict": "done", "_agent_answers": agent_answers, "_all_tools_called": all_tools_called}

    if next_domain == "code":
        _pre_register_gitlab_urls(raw)

    tools, system_prompt = _get_domain_tools(next_domain)
    if not tools:
        logger.warning(f"[dispatch_node] no tools for domain={next_domain}, finalizing")
        return {"_review_verdict": "done", "_agent_answers": agent_answers, "_all_tools_called": all_tools_called}

    # Inject resolved code context into system prompt
    if next_domain == "code":
        code_ctx = state.get("_code_context") or {}
        if code_ctx.get("gitlab_name") and code_ctx["gitlab_name"] != service:
            system_prompt += (
                f"\n\nIMPORTANT: The service '{service}' is registered in GitLab as '{code_ctx['gitlab_name']}'. "
                f"Always use '{code_ctx['gitlab_name']}' as the service_name parameter when calling tools."
            )
            if code_ctx.get("repo_url"):
                system_prompt += f"\nRepo URL: {code_ctx['repo_url']}"

    # Build focused query — different for same-domain vs new-domain
    prior_answers = [a for a in agent_answers if a["domain"] == next_domain]
    if same_domain and prior_answers:
        # Continuation pass: tell the agent exactly what was missing from its previous attempt
        prior_answer = prior_answers[-1]["answer"][:2000]
        focused_query = (
            f"You already investigated this question and provided a partial answer.\n\n"
            f"Original question: {raw}\n\n"
            f"Your previous answer:\n{prior_answer}\n\n"
            f"What is still missing: {reason}\n\n"
            f"Continue your investigation and provide the missing information. "
            f"Do not repeat what you already found — only add what was missing."
        )
        logger.info(f"[dispatch_node] same-domain continuation {next_domain}, missing={reason[:60]}")
    else:
        # New domain: fresh agent with prior context
        prior_context = "\n\n".join(
            f"[{a['domain'].upper()} findings]:\n{a['answer'][:1500]}" for a in agent_answers
        )
        focused_query = (
            f"Prior investigation context:\n{prior_context}\n\n"
            f"Original question: {raw}\n\n"
            f"You are the {next_domain} agent. Focus on: {reason}"
        )
        logger.info(f"[dispatch_node] new domain {next_domain}, reason={reason[:60]}")

    max_iter = 8 if next_domain == "code" else 5

    try:
        result = run_subagent(
            domain=next_domain,
            query=focused_query,
            service_name=service,
            namespace=namespace,
            tools=tools,
            system_prompt=system_prompt,
            max_iterations=max_iter,
            state=state,
        )
    except Exception as e:
        logger.warning(f"[dispatch_node] subagent domain={next_domain} failed: {e}")
        # Still append a failed entry so the reviewer sees this domain was attempted
        agent_answers.append({"domain": next_domain, "answer": f"[Agent failed: {e}]", "tools_called": []})
        return {"_review_verdict": "done", "_agent_answers": agent_answers, "_all_tools_called": all_tools_called}

    agent_answers.append({"domain": next_domain, "answer": result.answer, "tools_called": result.tools_called})
    all_tools_called.extend(result.tools_called)
    logger.info(f"[dispatch_node] {next_domain} agent done, total rounds={len(agent_answers)}")

    return {
        "_review_verdict": "loop",
        "_next_agent_domain": None,
        "_next_agent_same_domain": False,
        "_agent_answers": agent_answers,
        "_all_tools_called": all_tools_called,
    }


def _route_after_review(state: IncidentState) -> str:
    """Route to dispatch (run next subagent) or synthesize (done)."""
    verdict = state.get("_review_verdict") or "done"
    if verdict == "need_domain" and state.get("_next_agent_domain"):
        return "dispatch"
    return "synthesize"


def _route_after_dispatch(state: IncidentState) -> str:
    """After dispatch runs the subagent, always go back to reviewer."""
    agent_answers = state.get("_agent_answers") or []
    if len(agent_answers) < _MAX_AGENT_ROUNDS:
        return "review"
    return "synthesize"


def _synthesize_node(state: IncidentState) -> dict:
    """
    Final synthesis: combine all agent answers into one coherent response.
    """
    from src.core.llm import get_chat_llm
    from langchain_core.messages import HumanMessage

    raw = (state.get("raw_input") or "").strip()
    agent_answers = state.get("_agent_answers") or []
    all_tools_called = state.get("_all_tools_called") or []
    classification = state.get("_query_classification") or {}
    domain = classification.get("domain") or state.get("target_domain") or "knowledge"

    if len(agent_answers) == 1:
        # Single agent ran and reviewer said done -- no synthesis needed
        final = agent_answers[0]["answer"]
    else:
        sections = "\n\n".join(
            f"[{a['domain'].upper()} agent]:\n{a['answer'][:2000]}" for a in agent_answers
        )
        prompt = (
            f"Combine the following investigation results into one clear, specific answer.\n"
            f"Do not repeat information. Do not output tool calls.\n\n"
            f"Original question: {raw}\n\n"
            f"{sections}\n\n"
            f"Unified answer:"
        )
        try:
            resp = get_chat_llm().invoke([HumanMessage(content=prompt)])
            from src.agents.subagent import _strip_xml
            final = _strip_xml(resp.content or "")
        except Exception as e:
            logger.warning(f"[synthesize_node] failed: {e}")
            final = "\n\n".join(a["answer"] for a in agent_answers)

    finding_key = _DOMAIN_STATE_KEY.get(domain, "knowledge_findings")
    return {
        finding_key: {
            "issue": raw[:100],
            "summary": final,
            "suspected_root_cause": "",
            "confidence": "high",
            "severity": "info",
            "evidence": [{"tool": t, "iteration": i + 1} for i, t in enumerate(all_tools_called)],
            "limitations": [],
            "agent": domain,
            "_query_type": "agentic",
            "_agentic_result": {
                "answer": final,
                "tools_called": all_tools_called,
                "iterations": len(agent_answers),
                "escalated_to": agent_answers[-1]["domain"] if len(agent_answers) > 1 else None,
            },
        },
    }


def _classify_complexity(domain: str, raw: str, state: dict | None = None) -> str:
    """
    Determine if query is simple (direct fetch) or agentic (needs reasoning).
    Uses LLM domain router with keyword fallback.
    Also stores the router result for domain refinement in agentic path.
    """
    try:
        from src.graph.routers.domain_router import route_domain
        route = route_domain(raw, state=state)
        logger.info(f"[complexity] LLM route: domain={route.domain} complexity={route.complexity} confidence={route.confidence:.2f} reason={route.reason}")
        # Store for potential domain override in agentic path
        _classify_complexity._last_route = route
        return route.complexity
    except Exception as e:
        logger.warning(f"[complexity] LLM router failed: {e}, using keyword fallback")
        _classify_complexity._last_route = None
        return _keyword_complexity_fallback(raw)

_classify_complexity._last_route = None


def _keyword_complexity_fallback(raw: str) -> str:
    """Minimal fallback: if query starts with a command verb, it's simple. Otherwise agentic."""
    lower = raw.lower().strip()
    # Direct commands are simple
    if any(lower.startswith(s) for s in ("show ", "list ", "get ", "status ")):
        return "simple"
    return "agentic"


def _run_simple_path(domain: str, state: IncidentState, raw: str) -> dict | None:
    """
    Fast direct fetchers for simple queries. No LLM, just data retrieval.
    Uses the old keyword classifier to pick the right fetcher.
    """
    # Use existing keyword classifiers to pick the right fetcher
    sub_classification = _classify_query(domain, raw)
    query_type = sub_classification["query_type"]
    subtype = sub_classification.get("subtype", "general")

    if domain == "k8s":
        if query_type == "inventory":
            return _fetch_k8s_inventory(state, subtype)
        elif query_type == "logs":
            return _fetch_k8s_logs(state)
        elif query_type == "events":
            return _fetch_k8s_events(state)
        elif query_type == "hpa":
            return _fetch_k8s_hpa(state)

    elif domain == "gcp":
        if query_type in ("logs", "inventory"):
            from src.agents.gcp.direct_fetchers import fetch_gcp_logs
            return fetch_gcp_logs(state)
        elif query_type == "trace":
            from src.agents.gcp.direct_fetchers import fetch_trace
            return fetch_trace(state)

    elif domain in ("prometheus", "gcp") and query_type == "metrics":
        from src.agents.prometheus.direct_fetchers import fetch_metrics
        return fetch_metrics(state)

    elif domain == "code":
        if query_type == "mrs":
            from src.agents.code.direct_fetchers import fetch_mrs
            return fetch_mrs(state)
        elif query_type == "deployment":
            from src.agents.code.direct_fetchers import fetch_deployment
            return fetch_deployment(state)

    elif domain == "knowledge":
        if query_type in ("topology", "history"):
            from src.agents.knowledge.direct_fetchers import fetch_topology
            return fetch_topology(state)
        elif query_type == "runbook":
            from src.agents.knowledge.direct_fetchers import fetch_runbook
            return fetch_runbook(state)

    return None





def _get_domain_tools(domain: str) -> tuple:
    """Return (tools, system_prompt) for a domain."""
    if domain == "k8s":
        from src.agents.tools.k8s_tools import K8S_TOOLS, K8S_SYSTEM_PROMPT
        return K8S_TOOLS, K8S_SYSTEM_PROMPT
    elif domain == "gcp":
        from src.agents.tools.gcp_tools import GCP_TOOLS, GCP_SYSTEM_PROMPT
        return GCP_TOOLS, GCP_SYSTEM_PROMPT
    elif domain == "prometheus":
        from src.agents.tools.prometheus_tools import PROMETHEUS_TOOLS, PROMETHEUS_SYSTEM_PROMPT
        return PROMETHEUS_TOOLS, PROMETHEUS_SYSTEM_PROMPT
    elif domain == "code":
        from src.agents.tools.code_tools import CODE_TOOLS, CODE_SYSTEM_PROMPT
        return CODE_TOOLS, CODE_SYSTEM_PROMPT
    elif domain == "knowledge":
        from src.agents.tools.knowledge_tools import KNOWLEDGE_TOOLS, KNOWLEDGE_SYSTEM_PROMPT
        return KNOWLEDGE_TOOLS, KNOWLEDGE_SYSTEM_PROMPT
    return [], ""


def _run_full_agent_fallback(domain: str, state: IncidentState, classification: dict) -> dict:
    """Last resort: run the full investigation node for this domain."""
    try:
        if domain == "k8s":
            from src.graph.nodes.k8s_node import k8s_node
            result = k8s_node(state)
        elif domain == "gcp":
            from src.graph.nodes.gcp_node import gcp_node
            result = gcp_node(state)
        elif domain == "code":
            from src.graph.nodes.code_node import code_node
            result = code_node(state)
        else:
            from src.graph.nodes.knowledge_node import knowledge_node
            result = knowledge_node(state)
        if result:
            result["_query_classification"] = classification
        return result or {}
    except Exception as e:
        logger.warning(f"[direct_agent_graph] full_agent_fallback domain={domain} failed: {e}")
        return {"_query_classification": classification}


# ── Format answer ─────────────────────────────────────────────────────────────

@safe_node("format_direct_answer", fallback={"direct_answer": "Unable to generate answer.", "final_markdown": ""})
def _format_answer_node(state: IncidentState) -> dict:
    """
    Format the agent finding using the query-type-aware formatter.
    """
    from src.agents.response.direct_answer import format_direct_answer

    domain = state.get("target_domain") or state.get("router_classified_domain") or "knowledge"
    parsed = state.get("parsed_input") or {}
    service = (
        state.get("canonical_service_name")
        or parsed.get("service_name")
        or ""
    )
    question       = state.get("raw_input") or state.get("direct_question") or ""
    classification = state.get("_query_classification") or {}
    query_type     = classification.get("query_type", "investigation")

    finding_key = _DOMAIN_STATE_KEY.get(domain, "knowledge_findings")
    finding     = state.get(finding_key) or {}

    # Inventory / events / hpa → render as plain preformatted table
    # pod_inventory is handled entirely by render_direct_result via _pod_inventory sections
    if finding.get("_query_type") == "pod_inventory":
        inv = finding.get("_pod_inventory") or {}
        summary = finding.get("summary") or finding.get("issue") or "No results."
        logger.info(f"[format_direct_answer] pod_inventory domain={domain}")
        return _build_return(
            answer=summary,
            markdown=f"```\n{summary}\n```",
            confidence="high",
            domain=domain,
            service=service or inv.get("namespace", ""),
            parsed=parsed,
            state=state,
        )

    if finding.get("_query_type") == "log_summary":
        ls = finding.get("_log_summary") or {}
        health = ls.get("health", "healthy")
        conf = "high" if health == "healthy" else ("medium" if health == "warning" else "low")
        summary = finding.get("summary") or finding.get("issue") or "Logs fetched."
        logger.info(f"[format_direct_answer] log_summary domain={domain} health={health}")
        return _build_return(
            answer=summary,
            markdown=f"```\n{summary}\n```",
            confidence=conf,
            domain=domain,
            service=service or ls.get("pod_name", ""),
            parsed=parsed,
            state=state,
        )

    if finding.get("_query_type") == "event_summary":
        es = finding.get("_event_summary") or {}
        health = es.get("health", "healthy")
        conf = "high" if health == "healthy" else ("medium" if health == "warning" else "low")
        summary = finding.get("issue") or "Events fetched."
        logger.info(f"[format_direct_answer] event_summary domain={domain} health={health}")
        return _build_return(
            answer=summary,
            markdown=f"```\n{summary}\n```",
            confidence=conf,
            domain=domain,
            service=service or es.get("namespace", ""),
            parsed=parsed,
            state=state,
        )

    # Agentic sub-agent results
    if finding.get("_query_type") == "agentic":
        agentic = finding.get("_agentic_result") or {}
        answer = agentic.get("answer") or finding.get("summary") or "No answer generated."
        tools_used = agentic.get("tools_called") or []
        iterations = agentic.get("iterations", 0)
        conf = "high" if iterations > 1 else "medium"
        logger.info(f"[format_direct_answer] agentic domain={domain} tools={tools_used} iterations={iterations}")
        return _build_return(
            answer=answer,
            markdown=answer,
            confidence=conf,
            domain=domain,
            service=service,
            parsed=parsed,
            state=state,
        )

    # Lightweight direct findings (metrics, gcp_direct, code_direct, knowledge_direct)
    for qt in ("metrics", "gcp_direct", "code_direct", "knowledge_direct"):
        if finding.get("_query_type") == qt:
            payload_key = f"_{qt}" if qt != "metrics" else "_metrics_summary"
            payload = finding.get(payload_key) or {}
            summary = payload.get("summary") or finding.get("issue") or f"{qt} result."
            conf = finding.get("confidence") or "medium"
            logger.info(f"[format_direct_answer] {qt} domain={domain}")
            return _build_return(
                answer=summary,
                markdown=f"```\n{summary}\n```",
                confidence=conf,
                domain=domain,
                service=service,
                parsed=parsed,
                state=state,
            )

    if query_type in ("inventory", "events", "hpa", "logs") or finding.get("_query_type") == "inventory":
        summary  = finding.get("summary") or finding.get("issue") or "No results."
        markdown = f"```\n{summary}\n```"
        # Use actual confidence from finding — never HIGH when fetch failed
        conf = finding.get("confidence") or "high"
        logger.info(f"[format_direct_answer] table format domain={domain} query_type={query_type} confidence={conf}")
        return _build_return(
            answer=summary,
            markdown=markdown,
            confidence=conf,
            domain=domain,
            service=service,
            parsed=parsed,
            state=state,
        )

    # Investigation / logs / metrics → use domain-specific formatter
    result = format_direct_answer(
        domain=domain,
        finding=finding,
        question=question,
        service=service,
    )
    logger.info(
        f"[format_direct_answer] investigation format domain={domain} "
        f"service={service} confidence={result['confidence']}"
    )
    return _build_return(
        answer=result["answer"],
        markdown=result["markdown"],
        confidence=result["confidence"],
        domain=domain,
        service=service,
        parsed=parsed,
        state=state,
    )


def _build_return(
    answer: str,
    markdown: str,
    confidence: str,
    domain: str,
    service: str,
    parsed: dict,
    state: dict,
) -> dict:
    return {
        "direct_answer":         answer,
        "direct_answer_sources": [{"domain": domain, "confidence": confidence}],
        "final_answer":          answer,
        "final_markdown":        markdown,
        "confidence":            confidence,
        "routing_mode":          "direct",
        "target_domain":         domain,
        "previous_route":        "direct",
        "previous_domain":       domain,
        "active_service":        service,
        "active_namespace":      _resolve_namespace(state),
        "active_incident_id":    state.get("investigation_id") or "",
        "active_time_range": {
            "incident_time": parsed.get("incident_time") or "",
            "time_range":    parsed.get("time_range") or "",
        },
    }


# ── Graph builder ─────────────────────────────────────────────────────────────

def build_direct_agent_graph():
    """
    Graph structure:

        classify -> [simple_fetch | run_subagent]
                         |                |
               [format_answer]         review  <--+
                                         |        |
                                    [synthesize]  | (loop if more domains needed)
                                         |        |
                                    format_answer +--
                                         |
                                        END
    """
    builder = StateGraph(IncidentState)

    builder.add_node("classify",      _classify_node)
    builder.add_node("simple_fetch",  _simple_fetch_node)
    builder.add_node("run_subagent",  _run_subagent_node)
    builder.add_node("review",        _review_node)
    builder.add_node("dispatch",      _dispatch_node)
    builder.add_node("synthesize",    _synthesize_node)
    builder.add_node("format_answer", _format_answer_node)

    builder.set_entry_point("classify")

    builder.add_conditional_edges("classify", _route_complexity, {
        "simple_fetch": "simple_fetch",
        "run_subagent": "run_subagent",
    })

    builder.add_conditional_edges("simple_fetch", _route_after_simple, {
        "format_answer": "format_answer",
        "run_subagent":  "run_subagent",
    })

    # first subagent always goes to reviewer
    builder.add_edge("run_subagent", "review")

    # reviewer decides: dispatch next subagent or go to synthesize
    builder.add_conditional_edges("review", _route_after_review, {
        "dispatch":   "dispatch",
        "synthesize": "synthesize",
    })

    # dispatch runs the subagent then loops back to reviewer
    builder.add_conditional_edges("dispatch", _route_after_dispatch, {
        "review":     "review",
        "synthesize": "synthesize",
    })

    builder.add_edge("synthesize",    "format_answer")
    builder.add_edge("format_answer", END)

    return builder.compile()
