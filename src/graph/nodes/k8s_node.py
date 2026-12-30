import json

from src.agents.k8s import synthesize_k8s_finding
from src.common.errors import safe_node
from src.common.logger import get_logger
from src.graph.utils.compact_context import compact_context
from src.graph.utils.node_tracking import already_completed, mark_completed
from src.state.incident_state import IncidentState

logger = get_logger()

# Max log lines per pod — 150 lines is enough to capture a crash or OOM
_TAIL_LINES = 150
# Max pods to fetch logs from per component — avoids runaway in large deployments
_MAX_PODS_PER_COMPONENT = 3

def _fetch_gcp_fallback_logs(
    container_name: str,
    namespace: str,
    incident_window: object | None,
    pod_prefix: str = "",
) -> str:
    """Fetch ALL container logs from GCP when kubectl --previous is unavailable.

    GCP retains container stdout/stderr for 30 days — survives pod restarts,
    rescheduling, and node recycling. No pattern filtering: downstream
    intelligence (T0, failure chain, LLM) decides what's relevant.
    """
    from src.core.config import GCP_PROJECTS
    from src.integrations.gcp.gcp_logging import _query_logs

    if not GCP_PROJECTS:
        return ""

    # Time filter from incident window or last 24h
    if incident_window:
        start = incident_window.gcp_start()
        end = incident_window.gcp_end()
        time_filter = f'timestamp>="{start}" AND timestamp<="{end}"'
    else:
        from datetime import datetime, timedelta, timezone
        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(hours=24)
        time_filter = f'timestamp>="{start_dt.isoformat()}" AND timestamp<="{end_dt.isoformat()}"'

    # Container + namespace filter — no signal patterns, fetch everything
    container_filter = f'resource.labels.container_name="{container_name}"'
    if pod_prefix:
        container_filter += f' OR resource.labels.pod_name=~"{pod_prefix}.*"'

    log_filter = f'{time_filter} AND ({container_filter})'
    if namespace:
        log_filter += f' AND resource.labels.namespace_name="{namespace}"'

    # Severity >= WARNING to keep volume reasonable while capturing all crash evidence
    log_filter += ' AND severity>="WARNING"'

    all_entries: list[dict] = []
    for project_id in GCP_PROJECTS:
        try:
            entries = _query_logs(project_id, log_filter, limit=50)
            if entries and "error" not in entries[0]:
                all_entries.extend(entries)
        except Exception as e:
            logger.warning(f"[k8s_gcp_fallback] query failed project={project_id}: {e}")

    if not all_entries:
        return ""

    lines = [f"[GCP fallback logs for {container_name} — {len(all_entries)} entries]"]
    for entry in all_entries[:30]:
        ts = entry.get("timestamp", "")
        severity = entry.get("severity", "")
        payload = (
            entry.get("textPayload", "")
            or json.dumps(entry.get("jsonPayload", {}))[:500]
        )
        lines.append(f"  [{severity}] {ts} {payload[:300]}")

    result = "\n".join(lines)
    logger.info(f"[k8s_gcp_fallback] container={container_name} entries={len(all_entries)}")
    return result


def _is_historical_window(incident_window: object | None) -> bool:
    """Check if incident window ended > 1 hour ago (historical investigation)."""
    if not incident_window:
        return False
    from datetime import datetime, timedelta, timezone
    try:
        window_end = datetime.fromisoformat(
            incident_window.gcp_end().replace("Z", "+00:00")
        )
        return window_end < (datetime.now(timezone.utc) - timedelta(hours=1))
    except Exception:
        return False


def _fetch_historical_logs_from_cache(
    component_name: str,
    log_cache: dict,
) -> str:
    """Extract logs for a component from the BQ log_cache (populated by log_prefetch_node).

    Case 6a/6b: K8s node reads BQ cache for historical container logs,
    filtered by container_name matching the component.
    """
    if not log_cache or log_cache.get("source") != "bigquery":
        return ""

    entries = log_cache.get("entries") or []
    if not entries:
        return ""

    # Filter entries for this component (exact match or prefix match)
    matching = [
        e for e in entries
        if (e.get("resource", {}).get("labels", {}).get("container_name", "") == component_name
            or e.get("resource", {}).get("labels", {}).get("container_name", "").startswith(f"{component_name}-"))
    ]

    if not matching:
        return ""

    # Format as readable log lines (same format as GCP fallback)
    lines = [f"[BQ historical logs for {component_name} — {len(matching)} entries]"]
    # Show WARNING/ERROR first, then tail of all
    severity_order = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2, "INFO": 3, "DEBUG": 4, "DEFAULT": 5}
    matching.sort(key=lambda e: (severity_order.get(e.get("severity", "INFO"), 5), e.get("timestamp", "")))

    # Show up to 50 most relevant entries (errors/warnings first)
    for entry in matching[:50]:
        ts = (entry.get("timestamp") or "")[:19]
        severity = entry.get("severity", "")
        payload = entry.get("textPayload", "") or ""
        if not payload:
            jp = entry.get("jsonPayload") or {}
            payload = jp.get("message", "") if isinstance(jp, dict) else str(jp)[:300]
        lines.append(f"  [{severity}] {ts} {payload[:300]}")

    result = "\n".join(lines)
    logger.info(f"[k8s_bq_cache] component={component_name} matched={len(matching)} shown={min(50, len(matching))}")
    return result


def _fetch_component_logs(
    component: dict,
    namespace: str,
    errors: list,
    incident_window: object | None = None,
    log_cache: dict | None = None,
) -> list[dict]:
    """
    For a single resolved component, fetch logs from every matching pod.
    Returns list of per-pod evidence dicts, each containing:
      component, deployment, pod, container, restart_count,
      current_logs, previous_logs (only when restart_count > 0)

    HISTORICAL FIX: When incident window > 1 hour in the past:
    - SKIP live K8s pod logs (today's data is irrelevant for old incident)
    - SKIP live restart counts (today's restarts ≠ incident time restarts)
    - USE BQ log_cache (populated by log_prefetch_node) as primary source
    - FALLBACK to _fetch_gcp_fallback_logs() (Cloud Logging API)
    - Only call list_namespaced_pod() to confirm deployment exists
    """
    from src.integrations.kubernetes.kubernetes import _get_core, _labels, _ns

    dep_name = component.get("name", "")
    comp_type = component.get("type", "unknown")
    declared_containers: list[str] = component.get("containers", [])

    pod_evidence: list[dict] = []
    _is_historical = _is_historical_window(incident_window)

    # ── CASE 1: HISTORICAL INVESTIGATION ──────────────────────────────────────
    # Skip ALL live K8s data. Use BQ cache or GCP fallback only.
    if _is_historical:
        logger.info(f"[k8s_fanout] HISTORICAL mode for component={dep_name} — skipping live K8s data")

        # Case 6a: Try BQ log_cache first (already fetched by log_prefetch_node)
        bq_logs = _fetch_historical_logs_from_cache(dep_name, log_cache or {})

        # Case 3a: Fallback to GCP Cloud Logging if BQ cache empty
        if not bq_logs:
            try:
                bq_logs = _fetch_gcp_fallback_logs(
                    container_name=dep_name,
                    namespace=namespace,
                    incident_window=incident_window,
                    pod_prefix=dep_name,
                )
            except Exception as e:
                logger.warning(f"[k8s_gcp_fallback] historical fallback failed: {e}")
                errors.append(f"gcp_fallback({dep_name}): {e}")

        # Case 3b: Both BQ + GCP fallback empty — return with data limitation note
        if not bq_logs:
            logger.info(f"[k8s_fanout] HISTORICAL: no logs available for {dep_name} (BQ + GCP empty)")
            pod_evidence.append({
                "component":      dep_name,
                "component_type": comp_type,
                "deployment":     dep_name,
                "pod":            "(historical-no-data)",
                "container":      dep_name,
                "restart_count":  0,
                "current_logs":   "",
                "previous_logs":  "(no historical data available — BQ and Cloud Logging empty for this window)",
                "is_historical":  True,
                "data_source":    "none",
            })
            return pod_evidence

        # Case 1e: Optionally confirm deployment still exists (structural info only)
        deployment_exists = False
        try:
            core = _get_core()
            for label in _labels(dep_name):
                result = core.list_namespaced_pod(
                    namespace=_ns(namespace),
                    label_selector=label,
                )
                if result.items:
                    deployment_exists = True
                    break
        except Exception:
            pass  # Not critical — we already have historical logs

        pod_evidence.append({
            "component":         dep_name,
            "component_type":    comp_type,
            "deployment":        dep_name,
            "pod":               "(historical)",
            "container":         dep_name,
            "restart_count":     0,  # Case 1c: Don't use today's restart count
            "current_logs":      "",  # Case 1a: No live logs
            "previous_logs":     bq_logs,  # Case 1d: BQ/GCP historical data
            "is_historical":     True,
            "data_source":       "bigquery_cache" if "BQ historical" in bq_logs else "gcp_cloud_logging",
            "deployment_exists": deployment_exists,
        })

        logger.info(
            f"[k8s_fanout] HISTORICAL completed component={dep_name} "
            f"source={'bq_cache' if 'BQ historical' in bq_logs else 'gcp_fallback'} "
            f"deployment_exists={deployment_exists}"
        )
        return pod_evidence

    # ── CASE 4: CURRENT INVESTIGATION (< 1 hour) ─────────────────────────────
    # Use live K8s API as before — no changes to existing behavior.

    # Resolve pods via label selectors
    pods = []
    try:
        core = _get_core()
        for label in _labels(dep_name):
            result = core.list_namespaced_pod(
                namespace=_ns(namespace),
                label_selector=label,
            )
            if result.items:
                pods = result.items
                break
    except Exception as e:
        errors.append(f"list_pods({dep_name}): {e}")
        return []

    if not pods:
        logger.info(f"[k8s_fanout] no pods found component={dep_name}")
        # For recent investigations, try GCP fallback (pods may have just recycled)
        if incident_window:
            container_name = dep_name
            gcp_logs = ""
            try:
                gcp_logs = _fetch_gcp_fallback_logs(
                    container_name=container_name,
                    namespace=namespace,
                    incident_window=incident_window,
                    pod_prefix=dep_name,
                )
            except Exception as e:
                logger.warning(f"[k8s_gcp_fallback] no-pods fallback failed: {e}")
            if gcp_logs:
                pod_evidence.append({
                    "component":      dep_name,
                    "component_type": comp_type,
                    "deployment":     dep_name,
                    "pod":            "(recent-gcp-fallback)",
                    "container":      container_name,
                    "restart_count":  0,
                    "current_logs":   "",
                    "previous_logs":  gcp_logs,
                })
                return pod_evidence
        return []

    logger.info(f"[k8s_fanout] component={dep_name} type={comp_type} pods={len(pods)}")

    # Track which containers already had GCP fallback queried to avoid duplicates
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed

    _gcp_queried: set[str] = set()
    _gcp_lock = threading.Lock()

    def _fetch_pod_container_logs(
        pod, container: str, restarted_containers: list[str], total_restarts: int,
    ) -> dict:
        """Fetch logs for a single pod/container pair. Thread-safe."""
        pod_name = pod.metadata.name
        current_logs = ""
        previous_logs = ""

        try:
            current_logs = core.read_namespaced_pod_log(
                name=pod_name,
                namespace=_ns(namespace),
                container=container,
                tail_lines=_TAIL_LINES,
            ) or "(no logs)"
        except Exception as e:
            current_logs = f"(error: {e})"
            errors.append(f"get_logs({pod_name}/{container}): {e}")

        needs_previous = (
            container in restarted_containers
            or total_restarts > 0
        )

        if needs_previous:
            try:
                previous_logs = core.read_namespaced_pod_log(
                    name=pod_name,
                    namespace=_ns(namespace),
                    container=container,
                    tail_lines=_TAIL_LINES,
                    previous=True,
                ) or ""
            except Exception:
                previous_logs = ""

            if not previous_logs:
                with _gcp_lock:
                    already_queried = container in _gcp_queried
                    if not already_queried:
                        _gcp_queried.add(container)
                if not already_queried:
                    try:
                        gcp_logs = _fetch_gcp_fallback_logs(
                            container_name=container,
                            namespace=namespace,
                            incident_window=incident_window,
                            pod_prefix=dep_name,
                        )
                        if gcp_logs:
                            previous_logs = gcp_logs
                    except Exception as e:
                        logger.warning(f"[k8s_gcp_fallback] failed container={container}: {e}")

            if not previous_logs:
                previous_logs = "(no previous logs)"

        return {
            "component":      dep_name,
            "component_type": comp_type,
            "deployment":     dep_name,
            "pod":            pod_name,
            "container":      container,
            "restart_count":  total_restarts,
            "current_logs":   current_logs,
            "previous_logs":  previous_logs,
        }

    # Build list of (pod, container, restarted_containers, total_restarts) tasks
    fetch_tasks: list[tuple] = []
    for pod in pods[:_MAX_PODS_PER_COMPONENT]:
        total_restarts = 0
        restarted_containers: list[str] = []
        for cs in (pod.status.container_statuses or []):
            total_restarts += cs.restart_count
            if cs.restart_count > 0:
                restarted_containers.append(cs.name)

        containers_to_fetch: list[str] = (
            [c for c in declared_containers if c in
             {cs.name for cs in (pod.status.container_statuses or [])}]
            or [c.name for c in (pod.spec.containers or [])]
        )
        containers_to_fetch = [
            c for c in containers_to_fetch
            if c not in ("linkerd-proxy", "istio-proxy", "envoy", "otlp", "otel-collector", "fluentd", "filebeat")
        ] or containers_to_fetch

        for container in containers_to_fetch:
            fetch_tasks.append((pod, container, restarted_containers, total_restarts))

    # Execute all pod/container log fetches in parallel (max 6 concurrent)
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(fetch_tasks)))) as pool:
        futures = {
            pool.submit(_fetch_pod_container_logs, pod, container, restarted, restarts): (pod, container)
            for pod, container, restarted, restarts in fetch_tasks
        }
        for future in as_completed(futures):
            try:
                pod_evidence.append(future.result())
            except Exception as e:
                pod, container = futures[future]
                logger.warning(f"[k8s_fanout] parallel fetch failed pod={pod.metadata.name} container={container}: {e}")

    logger.info(
        f"[k8s_fanout] completed component={dep_name} "
        f"tasks={len(fetch_tasks)} results={len(pod_evidence)}"
    )

    return pod_evidence


@safe_node("k8s", fallback={"k8s_findings": {}, "raw_k8s_evidence": {}})
def k8s_node(state: IncidentState) -> dict:
    if already_completed(state, "k8s"):
        return {}
    
    parsed = state.get("parsed_input", {})
    service = state.get("resolved_k8s_name") or parsed.get("k8s_name") or parsed.get("service_name", "unknown")
    namespace = (
        state.get("resolved_namespace")
        or state.get("active_namespace")
        or state.get("user_default_namespace")
        or (parsed.get("namespace") if parsed.get("namespace") not in ("", "unknown") else "")
        or ""
    )
    incident_window = state.get("incident_window")
    _is_historical = _is_historical_window(incident_window)

    # ── HISTORICAL FAST PATH: Skip entirely ───────────────────────────────────
    # For historical investigations (> 1 hour old), K8s node adds no value:
    # - Live K8s state is irrelevant (pods recycled, events expired)
    # - BQ container logs are already processed by GCP node via log_prefetch_node
    # - The 40-50s LLM synthesis call is wasted on duplicate data
    # Return a minimal "skipped" result to save ~50s pipeline time.
    if _is_historical:
        logger.info(
            f"[k8s_node] HISTORICAL SKIP: incident window > 1 hour old, "
            f"K8s live state irrelevant. Container logs handled by GCP node via BQ cache. "
            f"Saving ~50s by skipping K8s LLM synthesis."
        )
        
        # Emit finding for UI visibility
        try:
            from src.core.data_events import emit_finding
            emit_finding({
                "title": "K8s node skipped (historical investigation)",
                "description": (
                    "Live K8s state (pods, events, restarts) is not relevant for this historical incident. "
                    "Container application logs are analysed via BigQuery by the GCP node."
                ),
                "severity": "info",
                "service": service,
            })
        except Exception:
            pass

        skipped_evidence = {
            "service": service,
            "namespace": namespace,
            "is_historical": True,
            "skipped": True,
            "reason": (
                "Historical investigation — K8s live state (pods, events, probes, restarts) "
                "does not reflect incident time. Container logs processed by GCP node via BigQuery."
            ),
            "data_limitation": (
                "K8s events (OOMKilled, liveness probes, CrashLoopBackOff, exit codes) "
                "are ephemeral and NOT available for historical incidents. "
                "Only container stdout/stderr logs (from BigQuery) are used as evidence."
            ),
        }

        # Minimal K8s findings — no LLM call needed
        minimal_findings = {
            "summary": (
                f"K8s node skipped for historical investigation of {service}. "
                f"Live cluster state does not represent incident time. "
                f"Container logs are analysed by GCP node via BigQuery cache."
            ),
            "findings": [],
            "suspected_root_cause": "",
            "confidence": "low",
            "is_historical_skip": True,
        }

        return {
            "k8s_findings": minimal_findings,
            "raw_k8s_evidence": skipped_evidence,
            "completed_nodes": mark_completed(state, "k8s"),
        }

    # ── CURRENT INVESTIGATION (< 1 hour) ─────────────────────────────────────
    try:
        from src.core.data_events import emit_finding
        emit_finding({
            "title": "Fetching Kubernetes pod logs and events",
            "description": "Collecting pod status, restarts, crash logs from K8s cluster",
            "severity": "info",
            "service": service,
        })
    except Exception:
        pass

    # Read component resolution from state — set by resolve_components_node (control plane)
    component_resolution = state.get("component_resolution") or {}
    resolved_components = component_resolution.get("components") or []
    target_deployments = [c["name"] for c in resolved_components if c.get("name")] or [service]

    errors: list[str] = []

    # ── Per-component pod log fanout ──────────────────────────────────────────
    components_to_scan = resolved_components or [{"name": service, "type": "unknown", "containers": []}]
    all_pod_evidence: list[dict] = []
    for comp in components_to_scan:
        pod_ev = _fetch_component_logs(comp, namespace, errors, incident_window, None)
        all_pod_evidence.extend(pod_ev)

    # ── Namespace events ──────────────────────────────────────────────────────
    events = None
    try:
        from src.tools.kubernetes.events import get_events
        events = get_events.invoke({"namespace": namespace})
    except Exception as e:
        errors.append(f"get_events failed: {e}")

    # ── Build evidence dict ───────────────────────────────────────────────────
    evidence = {
        "service":            service,
        "namespace":          namespace,
        "target_deployments": target_deployments,
        "component_logs":     all_pod_evidence,
        "events":             events,
        "restarts":           [],
        "oom_signals":        [],
        "probe_failures":     [],
        "errors":             errors,
        "is_historical":      False,
    }

    # ── Backward-compat flat fields ───────────────────────────────────────────
    all_logs_text = "\n".join(
        (e.get("current_logs") or "") + "\n" + (e.get("previous_logs") or "")
        for e in all_pod_evidence
    )
    evidence["logs"]          = all_logs_text or None
    evidence["previous_logs"] = "\n".join(
        e.get("previous_logs") or ""
        for e in all_pod_evidence
        if e.get("restart_count", 0) > 0
        or (e.get("previous_logs") or "").startswith("[GCP fallback")
        or (e.get("previous_logs") or "").startswith("[BQ historical")
    ) or None

    # ── Investigation window ──────────────────────────────────────────────────
    if incident_window:
        evidence["investigation_window"] = {
            "start":      incident_window.gcp_start(),
            "end":        incident_window.gcp_end(),
            "user_start": incident_window.user_start.isoformat(),
            "user_end":   incident_window.user_end.isoformat(),
        }

    # ── Signal detection ──────────────────────────────────────────────────────
    text_blob = json.dumps(evidence, default=str).lower()

    if "oomkilled" in text_blob or "out of memory" in text_blob:
        evidence["oom_signals"].append("OOMKilled / out-of-memory signal found")
    if "liveness probe failed" in text_blob:
        evidence["probe_failures"].append("liveness probe failure found")
    if "readiness probe failed" in text_blob:
        evidence["probe_failures"].append("readiness probe failure found")
    if "restart" in text_blob or "restartcount" in text_blob:
        evidence["restarts"].append("restart signal found")

    # ── Truncate evidence before LLM synthesis ────────────────────────────────
    _MAX_LOG_CHARS_PER_ENTRY = 8000
    truncated_pod_evidence = []
    for entry in all_pod_evidence:
        truncated_pod_evidence.append({
            **entry,
            "current_logs":  (entry.get("current_logs") or "")[:_MAX_LOG_CHARS_PER_ENTRY],
            "previous_logs": (entry.get("previous_logs") or "")[:_MAX_LOG_CHARS_PER_ENTRY],
        })

    evidence_for_llm = {
        **evidence,
        "component_logs": truncated_pod_evidence,
        "logs":           (evidence.get("logs") or "")[:40000],
        "previous_logs":  (evidence.get("previous_logs") or "")[:20000],
        "events":         str(evidence.get("events") or "")[:8000],
    }

    # ── LLM synthesis ─────────────────────────────────────────────────────────
    pod_summary = [
        f"{e['component']}/{e['pod']}/{e['container']} restarts={e['restart_count']}"
        for e in all_pod_evidence
    ]

    task_prompt = (
        f"Investigate Kubernetes evidence for service={service}, namespace={namespace}. "
        f"Resolved components: {target_deployments}. "
        f"Pod evidence collected: {pod_summary}. "
        "For each component, analyse pod status, restarts, OOMKilled, probe failures, "
        "previous crash logs, and events. "
        "Distinguish findings per component — do not merge api and compute evidence. "
        "Do not claim root cause if evidence is unavailable."
    )

    result = synthesize_k8s_finding(
        task=task_prompt,
        context=compact_context(state),
        tool_evidence=json.dumps(evidence_for_llm, default=str),
    )

    # Trace hook — log K8s agent findings
    try:
        from src.observability.trace_hooks import trace_agent_findings
        trace_state = dict(state)
        trace_state["k8s_findings"] = result.model_dump()
        trace_agent_findings(trace_state, agent="k8s")
    except Exception:
        pass

    return {
        "k8s_findings":    result.model_dump(),
        "raw_k8s_evidence": evidence,
        "completed_nodes": mark_completed(state, "k8s"),
    }
