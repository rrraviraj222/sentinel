"""Pipeline Failure Investigator — Signal-Following Architecture.

Core engine that:
1. Fetches pipeline metadata + failed job logs
2. Runs Tier 1 regex signal extraction
3. Runs Tier 2 LLM failure interpretation
4. Investigates all failure groups in parallel (same function for all)
5. Detects regression (was it passing before?)
6. Synthesizes a unified report

No category-based routing. Follows available signals.
"""

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Optional

from src.common.logger import get_logger
from src.core.llm import get_chat_llm
from src.intelligence.pipeline.client import (
    fetch_pipeline_info,
    fetch_pipeline_jobs,
    fetch_job_log,
    fetch_pipeline_history,
    get_failed_jobs,
    get_pipeline_age_days,
    should_attempt_trace_investigation,
)
from src.intelligence.pipeline.log_parser import extract_signals, ExtractedSignals
from src.intelligence.pipeline.schemas import (
    FailureGroup,
    LLMParsedFailures,
    InvestigationResult,
    RegressionInfo,
    PipelineFailureReport,
)
from src.intelligence.pipeline.prompts import (
    FAILURE_EXTRACTION_PROMPT,
    PIPELINE_SYNTHESIS_PROMPT,
)

logger = get_logger()


# ── Main Entry Point ───────────────────────────────────────────────────────────


def investigate_pipeline(project_path: str, pipeline_id: int) -> Optional[PipelineFailureReport]:
    """Investigate a pipeline failure end-to-end.

    This is the main entry point. It:
    1. Fetches pipeline info and jobs
    2. For each failed job: extracts signals + LLM interprets failures
    3. Investigates all failure groups in parallel
    4. Detects regression
    5. Synthesizes final report

    Returns PipelineFailureReport or None if pipeline not found/accessible.
    """
    logger.info(f"[pipeline_investigator] starting investigation: {project_path}#{pipeline_id}")

    # Step 1: Fetch pipeline metadata
    pipeline_info = fetch_pipeline_info(project_path, pipeline_id)
    if not pipeline_info:
        logger.error(f"[pipeline_investigator] could not fetch pipeline {pipeline_id}")
        return None

    # Step 2: Fetch jobs and identify failed ones
    all_jobs = fetch_pipeline_jobs(project_path, pipeline_id)
    failed_jobs = get_failed_jobs(all_jobs)

    if not failed_jobs:
        logger.info(f"[pipeline_investigator] no failed jobs in pipeline {pipeline_id}")
        # Check if pipeline is marked failed but no jobs failed — look for other causes
        pipeline_status = pipeline_info.get("status", "")
        if pipeline_status == "failed":
            # Look for jobs with status "manual", "skipped", or "canceled" that might explain
            skipped = [j for j in all_jobs if j.get("status") in ("skipped", "canceled")]
            manual = [j for j in all_jobs if j.get("status") == "manual"]
            # Check if there's a downstream pipeline that failed
            return _build_failed_no_jobs_report(pipeline_info, project_path, all_jobs, skipped, manual)
        return _build_no_failure_report(pipeline_info, project_path)

    logger.info(f"[pipeline_investigator] {len(failed_jobs)} failed jobs found")

    # Check if all failed jobs are bridge/trigger jobs — follow downstream pipeline
    bridge_failures = [j for j in failed_jobs if j.get("_is_bridge")]
    regular_failures = [j for j in failed_jobs if not j.get("_is_bridge")]

    if bridge_failures and not regular_failures:
        # All failures are downstream triggers — follow the first one
        downstream = _follow_downstream_pipeline(bridge_failures)
        if downstream:
            ds_project, ds_pipeline_id = downstream
            logger.info(f"[pipeline_investigator] following downstream pipeline: {ds_project}#{ds_pipeline_id}")
            downstream_report = investigate_pipeline(ds_project, ds_pipeline_id)
            if downstream_report:
                return downstream_report

    # Step 3: For each failed job — fetch log, extract signals, LLM parse
    all_failure_groups: list[tuple[FailureGroup, ExtractedSignals]] = []
    job_summaries: list[dict] = []

    for job in failed_jobs:
        job_id = job["id"]
        job_name = job.get("name", f"job-{job_id}")
        logger.info(f"[pipeline_investigator] processing job: {job_name} (id={job_id})")

        # Fetch log
        raw_log = fetch_job_log(project_path, job_id)
        if not raw_log:
            logger.warning(f"[pipeline_investigator] could not fetch log for job {job_id}")
            job_summaries.append({"name": job_name, "stage": job.get("stage", ""), "duration": job.get("duration", 0), "log_available": False})
            continue

        # Tier 1: Regex signal extraction
        signals = extract_signals(raw_log)

        # Tier 2: LLM failure interpretation
        parsed = _llm_parse_failures(
            job_name=job_name,
            pipeline_id=pipeline_id,
            branch=pipeline_info.get("ref", ""),
            signals=signals,
        )

        if parsed:
            for group in parsed.failure_groups:
                # Enrich group with regex signals not captured by LLM
                if not group.trace_ids and signals.trace_ids:
                    group.trace_ids = signals.trace_ids[:3]
                all_failure_groups.append((group, signals))

            job_summaries.append({
                "name": job_name,
                "stage": job.get("stage", ""),
                "duration": job.get("duration", 0),
                "log_available": True,
                "failures": len(parsed.failure_groups),
                "summary": parsed.overall_summary,
            })
        else:
            job_summaries.append({"name": job_name, "stage": job.get("stage", ""), "duration": job.get("duration", 0), "log_available": True, "failures": 0})

    # Step 4: Investigate all failure groups in parallel
    can_use_traces = should_attempt_trace_investigation(pipeline_info)
    # Pass the pipeline start time so investigation queries the right window
    pipeline_time = pipeline_info.get("created_at") or pipeline_info.get("updated_at")
    investigation_results = _investigate_all_groups(all_failure_groups, can_use_traces, pipeline_time)

    # Step 5: Regression detection
    regression = _detect_regression(
        project_path=project_path,
        ref=pipeline_info.get("ref", ""),
        current_pipeline_id=pipeline_id,
    )

    # Step 6: Synthesize final report
    report = _synthesize_report(
        pipeline_info=pipeline_info,
        project_path=project_path,
        job_summaries=job_summaries,
        failure_groups=all_failure_groups,
        investigation_results=investigation_results,
        regression=regression,
    )

    logger.info(f"[pipeline_investigator] investigation complete: confidence={report.confidence if report else 'N/A'}")
    return report


# ── Tier 2: LLM Failure Parsing ────────────────────────────────────────────────


def _llm_parse_failures(
    job_name: str,
    pipeline_id: int,
    branch: str,
    signals: ExtractedSignals,
) -> Optional[LLMParsedFailures]:
    """Use LLM to interpret what failed and why from the log + extracted signals."""
    try:
        llm = get_chat_llm()
        structured_llm = llm.with_structured_output(LLMParsedFailures)

        messages = FAILURE_EXTRACTION_PROMPT.format_messages(
            job_name=job_name,
            pipeline_id=pipeline_id,
            branch=branch,
            trace_ids=", ".join(signals.trace_ids[:5]) or "none found",
            status_codes=", ".join(str(c) for c in signals.actual_status_codes[:10]) or "none",
            endpoints="\n".join(signals.endpoint_urls[:10]) or "none found",
            is_upstream=str(signals.is_upstream_error),
            connection_errors=str(signals.has_connection_error),
            auth_errors=str(signals.has_auth_error),
            timeout=str(signals.has_timeout),
            log_content=signals.raw_log_tail[:40000],  # LLM context limit safety
        )

        result = structured_llm.invoke(messages)
        logger.info(f"[pipeline_investigator] LLM parsed {len(result.failure_groups)} failure groups for {job_name}")
        return result

    except Exception as e:
        logger.error(f"[pipeline_investigator] LLM parsing failed: {e}")
        return None


# ── Signal-Following Investigation ─────────────────────────────────────────────


def _investigate_all_groups(
    groups: list[tuple[FailureGroup, ExtractedSignals]],
    can_use_traces: bool,
    pipeline_time: Optional[str] = None,
) -> list[InvestigationResult]:
    """Investigate all failure groups in parallel using the same function.

    No category routing — each group follows its available signals.
    """
    if not groups:
        return []

    # Cap parallelism at 5 to avoid overwhelming external APIs
    max_workers = min(len(groups), 5)

    results: list[InvestigationResult] = []

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(_investigate_single_group, group, signals, can_use_traces, pipeline_time): group.group_id
            for group, signals in groups
        }

        for future in as_completed(futures):
            group_id = futures[future]
            try:
                result = future.result()
                results.append(result)
            except Exception as e:
                logger.error(f"[pipeline_investigator] investigation failed for group {group_id}: {e}")
                results.append(InvestigationResult(
                    group_id=group_id,
                    trace_found=False,
                    trace_note=f"Investigation error: {str(e)[:100]}",
                ))

    return results


def _investigate_single_group(
    group: FailureGroup,
    signals: ExtractedSignals,
    can_use_traces: bool,
    pipeline_time: Optional[str] = None,
) -> InvestigationResult:
    """Investigate a single failure group by following available signals.

    This is the SAME function for ALL failure types.
    It doesn't know or care what "category" the failure is.
    It just follows the data.

    If a failing service is identified (via trace or endpoint or LLM), it triggers
    Sentinel's full multi-agent investigation on that service — GCP, K8s,
    Code, Knowledge agents all run with the context pre-filled.
    """
    result = InvestigationResult(group_id=group.group_id)
    logger.info(f"[pipeline_investigator] investigating group={group.group_id} traces={group.trace_ids[:2]} endpoint={group.endpoint} probable_service={group.probable_service}")

    # Signal 1: Has trace IDs? → fetch distributed trace
    if group.trace_ids and can_use_traces:
        logger.info(f"[pipeline_investigator] following trace signal: {group.trace_ids[:3]}")
        trace_result = _follow_trace_signal(group.trace_ids)
        if trace_result:
            result.trace_found = True
            result.failing_service = trace_result.get("service")
            result.error_time = trace_result.get("error_time")
            logger.info(f"[pipeline_investigator] trace resolved: service={result.failing_service} time={result.error_time}")
            # Add trace as evidence
            result.evidence_items.append({
                "source": "TRACE",
                "signal_type": "distributed_trace",
                "severity": "error",
                "summary": f"Trace {group.trace_ids[0][:16]}... shows error in {result.failing_service}: {trace_result.get('error_message', '')}",
                "service": result.failing_service or "",
            })
        else:
            logger.info(f"[pipeline_investigator] trace lookup returned no results")
    elif group.trace_ids and not can_use_traces:
        result.trace_note = "Pipeline exceeds GCP trace retention (30 days). Using log-based investigation."

    # Signal 2: If we don't have a service from trace, use LLM's probable_service
    if not result.failing_service and group.probable_service:
        result.failing_service = _clean_service_name(group.probable_service)
        logger.info(f"[pipeline_investigator] using LLM probable_service={result.failing_service}")

    # Signal 3: Has a failing service? → run full multi-agent investigation
    if result.failing_service:
        # Clean the service name and resolve against registry
        clean_service = _clean_service_name(result.failing_service)
        resolved = _resolve_service_from_registry(clean_service)
        if resolved:
            clean_service = resolved
        result.failing_service = clean_service
        # Use error_time from trace, or pipeline time as fallback
        investigation_time = result.error_time or pipeline_time
        logger.info(f"[pipeline_investigator] running service investigation on: {clean_service} at time={investigation_time}")
        svc_result = _run_service_investigation(clean_service, investigation_time, trace_ids=group.trace_ids)
        result.logs_summary = svc_result.get("logs_summary")
        result.pod_state = svc_result.get("pod_state")
        result.recent_changes = svc_result.get("recent_changes")
        result.metrics_summary = svc_result.get("metrics_summary")
        result.rca_summary = svc_result.get("rca_summary")
        result.root_service = svc_result.get("root_service")
        result.fix_recommendation = svc_result.get("fix_recommendation")
        result.dependency_root = svc_result.get("dependency_root")
        result.evidence_items = svc_result.get("evidence_items", [])
        logger.info(f"[pipeline_investigator] service investigation result: logs={bool(result.logs_summary)} pods={bool(result.pod_state)} changes={bool(result.recent_changes)} metrics={bool(result.metrics_summary)} rca={bool(result.rca_summary)}")

    # Signal 4: Has endpoint but no service? → search logs by URL
    elif group.endpoint and not result.failing_service:
        logger.info(f"[pipeline_investigator] following endpoint signal: {group.endpoint}")
        logs_result = _follow_endpoint_signal(group.endpoint)
        result.logs_summary = logs_result.get("logs_summary")
        if logs_result.get("service"):
            result.failing_service = logs_result["service"]
            svc_result = _run_service_investigation(result.failing_service, None)
            result.pod_state = svc_result.get("pod_state")
            result.recent_changes = svc_result.get("recent_changes")
            result.metrics_summary = svc_result.get("metrics_summary")

    # Signal 5: Has error message? → search similar incidents
    if group.error_message:
        similar = _search_similar_incidents(group.error_message)
        result.similar_incidents = similar

    return result


def _follow_trace_signal(trace_ids: list[str]) -> Optional[dict]:
    """Follow trace IDs to find the error span and failing service."""
    try:
        from src.integrations.gcp.gcp_traces import get_trace_details
    except ImportError:
        logger.warning("[pipeline_investigator] GCP traces integration not available")
        return None

    for tid in trace_ids[:3]:
        try:
            trace = get_trace_details(tid)
            # get_trace_details always returns a dict — check if it has actual spans
            spans = trace.get("spans", [])
            total = trace.get("total_spans", 0)
            error_msg = trace.get("error", "")

            if not spans and total == 0:
                logger.warning(f"[pipeline_investigator] trace {tid}: no spans found. error={error_msg}")
                continue

            logger.info(f"[pipeline_investigator] trace {tid}: found {len(spans)} spans, total={total}")

            # Find error span (span with error status or 5xx)
            error_span = _find_error_span(trace)
            if error_span:
                return error_span
            else:
                # Trace exists but no error span found — might still be useful
                # Try to get the failing service from failed_services field
                failed_services = trace.get("failed_services", [])
                if failed_services:
                    svc = failed_services[0] if isinstance(failed_services[0], str) else failed_services[0].get("service", "")
                    logger.info(f"[pipeline_investigator] trace {tid}: no error span but failed_services={failed_services}")
                    return {"service": svc, "error_time": "", "error_message": "from trace failed_services"}
        except Exception as e:
            logger.warning(f"[pipeline_investigator] trace lookup failed for {tid}: {e}")
            continue

    return None


def _find_error_span(trace: dict) -> Optional[dict]:
    """Find the deepest (most downstream) error span in a trace.
    
    The deepest error span is the real root cause — it's the service that actually
    failed, not the one that propagated the error upstream.
    """
    spans = trace.get("spans", [])
    if isinstance(trace, list):
        spans = trace

    # Collect ALL error spans, then return the deepest one (latest start_time or last in chain)
    error_spans = []

    for span in spans:
        # Check status — can be dict {"code": 2} or string "ERROR"
        status = span.get("status", {})
        is_error = False

        if isinstance(status, dict) and status.get("code") == 2:
            is_error = True
        elif isinstance(status, str) and status.upper() == "ERROR":
            is_error = True

        # Check for HTTP error status in attributes or direct fields
        if not is_error:
            attrs = span.get("attributes", {}) or span.get("labels", {})
            http_status = (
                attrs.get("http.status_code")
                or attrs.get("http.response.status_code")
                or attrs.get("/http/status_code")
                or span.get("http_status")
            )
            if http_status and int(http_status) >= 500:
                is_error = True

        if is_error:
            error_spans.append(span)

    if not error_spans:
        return None

    # Find the deepest span (latest start_time = most downstream in the call chain)
    # The deepest span is the actual root cause, not the one propagating
    deepest = max(error_spans, key=lambda s: s.get("start_time", s.get("startTime", "")))

    return {
        "service": deepest.get("service", deepest.get("displayName", "")),
        "error_time": deepest.get("startTime", deepest.get("start_time", "")),
        "error_message": _extract_error_message(deepest),
        "span_name": deepest.get("displayName", deepest.get("name", "")),
    }


def _extract_error_message(span: dict) -> str:
    """Extract the best error message from a span."""
    # Check status message
    status = span.get("status", {})
    if isinstance(status, dict) and status.get("message"):
        return status["message"]
    
    # Check http.response.body in labels/attributes
    labels = span.get("labels", {}) or span.get("attributes", {})
    body = labels.get("http.response.body", "")
    if body:
        return body[:200]
    
    # Check http_status
    http_status = span.get("http_status") or labels.get("/http/status_code", "")
    if http_status:
        return f"HTTP {http_status}"
    
    return "ERROR status"


def _run_service_investigation(service: str, error_time: Optional[str], trace_ids: list[str] = None) -> dict:
    """Run a full multi-agent investigation on a failing service.

    This is the core of the "mini-RCA": once pipeline investigation identifies
    WHICH service failed and WHEN, we hand off to Sentinel's existing agents.

    Strategy:
    1. Try to invoke the full incident graph (multi-agent, with budget)
    2. If that fails or service isn't in registry, fall back to direct integration calls

    The full graph gives us: GCP agent, K8s agent, Code agent, Knowledge agent,
    dependency pivot, evidence fusion — the complete investigation.
    """
    logger.info(f"[pipeline_investigator] _run_service_investigation: service={service} error_time={error_time} trace_ids={trace_ids[:2] if trace_ids else []}")

    # Attempt full graph invocation if service is in registry
    full_result = _invoke_full_investigation(service, error_time, trace_ids=trace_ids)
    if full_result:
        logger.info(f"[pipeline_investigator] full investigation returned data for {service}")
        return full_result

    # Fallback: call integrations directly (works even if service not in registry)
    logger.info(f"[pipeline_investigator] falling back to direct integrations for {service}")
    return _direct_service_investigation(service, error_time)


def _invoke_full_investigation(service: str, error_time: Optional[str], trace_ids: list[str] = None) -> Optional[dict]:
    """Try to run the full Sentinel investigation graph on a service.

    This triggers the same multi-agent pipeline that runs when a user asks
    "why is {service} failing?" — GCP agent, K8s agent, Code agent, etc.

    Returns None if it can't run (service not in registry, graph error, etc.)
    """
    try:
        from src.graph.builders.incident_graph import build_graph
        from src.core.config import DEFAULT_NAMESPACE
        import uuid

        # Build the query as if the user asked about this service
        query = f"why is {service} failing?"
        if error_time:
            query += f" (around {error_time})"

        # Pre-fill state with what we already know from the pipeline investigation
        invoke_state = {
            "raw_input": query,
            "service_name": service,
            "namespace": DEFAULT_NAMESPACE,
            "investigation_id": f"pipeline-mini-{uuid.uuid4().hex[:8]}",
            "router_classified_intent": "investigate",
            # Force budget exhaustion — agents run once, then straight to RCA
            "investigation_budget": {
                "agent_calls": 3,
                "graph_rounds": 5,
                "current_round": 5,
                "remaining_rounds": 1,
                "exhausted": True,  # Force exhausted — skips replan loop
                "stop_reason": "pipeline mini-investigation",
                "max_rounds": 6,
            },
            "budget_stop_early": True,
            "budget_stop_reason": "pipeline mini-investigation budget",
        }

        # Pass trace IDs so the GCP agent can look them up directly
        if trace_ids:
            invoke_state["trace_id"] = trace_ids

        # Add time context if we have it
        if error_time:
            invoke_state["time_range"] = f"around {error_time}"

        graph = build_graph()
        config = {"configurable": {"thread_id": invoke_state["investigation_id"]}}

        # Run with a timeout-like budget constraint
        result = graph.invoke(invoke_state, config=config)

        if not result:
            return None

        # Extract the useful findings from the full investigation
        extracted = {}

        # MOST IMPORTANT: The full RCA (root cause analysis)
        final_rca = result.get("final_rca") or result.get("rca_report") or {}
        if final_rca:
            # The full RCA has the actual root cause — this is the gold
            rca_summary = (
                final_rca.get("why_it_happened")
                or final_rca.get("probable_root_cause")
                or final_rca.get("summary")
                or ""
            )
            if rca_summary:
                extracted["rca_summary"] = rca_summary[:500]
            root_svc = final_rca.get("root_service") or ""
            if root_svc:
                extracted["root_service"] = root_svc
            # Short/long term fixes
            short_fix = final_rca.get("short_term_fix", "")
            long_fix = final_rca.get("long_term_fix", "")
            if short_fix or long_fix:
                extracted["fix_recommendation"] = f"Short-term: {short_fix}. Long-term: {long_fix}".strip(". ")

        # GCP findings
        gcp = result.get("gcp_findings") or {}
        if gcp:
            issue = gcp.get("issue", "")
            evidence = gcp.get("evidence", [])
            error_msgs = [e.get("summary", "")[:100] for e in evidence[:5] if e.get("severity") in ("error", "critical")]
            extracted["logs_summary"] = issue[:300] if issue else ("; ".join(error_msgs) if error_msgs else None)

        # K8s findings
        k8s = result.get("k8s_findings") or {}
        if k8s:
            issue = k8s.get("issue", "")
            evidence = k8s.get("evidence", [])
            pod_info = [e.get("summary", "")[:80] for e in evidence if "pod" in e.get("signal_type", "").lower()]
            extracted["pod_state"] = "; ".join(pod_info[:3]) if pod_info else (issue[:100] if issue else None)

        # Code findings — this has the MR details and diffs
        code = result.get("code_findings") or {}
        if code:
            issue = code.get("issue", "")
            evidence = code.get("evidence", [])
            # Get MR-level details from evidence
            code_details = []
            for e in evidence[:5]:
                summary = e.get("summary", "")
                if summary:
                    code_details.append(summary[:120])
            extracted["recent_changes"] = issue[:300] if issue else ("; ".join(code_details) if code_details else None)

        # Metrics from GCP evidence
        gcp_evidence = (result.get("gcp_findings") or {}).get("evidence", [])
        metrics_items = [e.get("summary", "")[:80] for e in gcp_evidence if e.get("signal_type") == "metric"]
        if metrics_items:
            extracted["metrics_summary"] = "; ".join(metrics_items[:3])

        # Dependency pivot results
        pivot = result.get("dependency_pivot_result") or {}
        if pivot and pivot.get("root_service"):
            extracted["dependency_root"] = f"Dependency pivot: root service is {pivot['root_service']} (reported: {pivot.get('reported_service', '')})"

        # Evidence items — structured proof backing the claims
        all_evidence = []
        for source_key in ("gcp_findings", "k8s_findings", "code_findings"):
            findings = result.get(source_key) or {}
            evidence_list = findings.get("evidence", [])
            for ev in evidence_list[:5]:
                if isinstance(ev, dict):
                    # Try multiple possible summary fields
                    summary = (
                        ev.get("summary")
                        or ev.get("description")
                        or ev.get("message")
                        or ev.get("issue")
                        or ev.get("detail")
                        or ev.get("text")
                        or ""
                    )
                    if summary:
                        all_evidence.append({
                            "source": source_key.replace("_findings", "").upper(),
                            "signal_type": ev.get("signal_type", ev.get("type", "")),
                            "severity": ev.get("severity", "info"),
                            "summary": summary[:150],
                            "service": ev.get("service", service),
                        })
        # Add trace evidence if available
        if result.get("trace_findings"):
            for tf in result["trace_findings"][:3]:
                if isinstance(tf, dict):
                    all_evidence.append({
                        "source": "TRACE",
                        "signal_type": "trace_span",
                        "severity": "error",
                        "summary": tf.get("summary", str(tf)[:100]),
                        "service": tf.get("service", ""),
                    })
        if all_evidence:
            extracted["evidence_items"] = all_evidence

        # If we got meaningful data, return it
        if any(extracted.values()):
            logger.info(f"[pipeline_investigator] full investigation completed for {service}: keys={list(k for k,v in extracted.items() if v)}")
            return extracted

        return None

    except Exception as e:
        logger.info(f"[pipeline_investigator] full investigation failed for {service}: {e}, using direct approach")
        return None


def _direct_service_investigation(service: str, error_time: Optional[str]) -> dict:
    """Investigate a failing service using Sentinel's existing integration layers.

    Calls the same integrations the full investigation pipeline uses:
    - GCP: error logs around the failure time
    - K8s: pod state, restarts, OOM kills
    - GitLab: recent MRs and commits
    - Prometheus: error rate and latency metrics
    """
    result = {}

    # ── GCP Logs: error logs around the failure time ──────────────────────────
    try:
        from src.integrations.gcp.gcp_logging import _query_logs
        from src.core.config import GCP_PROJECTS

        if GCP_PROJECTS and error_time:
            logs = _query_logs(
                project_id=GCP_PROJECTS[0],
                service_name=service,
                time_start=error_time,
                window_minutes=10,
                severity="ERROR",
                limit=30,
            )
            if logs:
                # Extract key error messages
                error_messages = []
                for log in logs[:5]:
                    msg = log.get("textPayload", "") or log.get("jsonPayload", {}).get("message", "")
                    if msg:
                        error_messages.append(msg[:120])
                result["logs_summary"] = (
                    f"Found {len(logs)} error logs for {service}. "
                    f"Key errors: {'; '.join(error_messages[:3])}"
                    if error_messages else f"Found {len(logs)} error logs for {service}"
                )
            else:
                result["logs_summary"] = f"No error logs found for {service} in 10-minute window"
    except Exception as e:
        logger.debug(f"[pipeline_investigator] GCP log search failed for {service}: {e}")

    # ── K8s: pod state, restarts, OOM ─────────────────────────────────────────
    try:
        from src.integrations.kubernetes.kubernetes import get_pods_for_deployment

        namespace = _resolve_namespace_for_service(service)
        pods = get_pods_for_deployment(service, namespace=namespace)
        if pods:
            total = len(pods)
            running = [p for p in pods if p.get("status") == "Running"]
            unhealthy = [p for p in pods if p.get("status") != "Running"]
            restarting = [p for p in pods if (p.get("restart_count") or 0) > 0]
            oom = [p for p in pods if "OOMKilled" in str(p.get("last_termination_reason", ""))]

            parts = [f"{total} pods"]
            if unhealthy:
                parts.append(f"{len(unhealthy)} unhealthy ({', '.join(p.get('status','?') for p in unhealthy[:3])})")
            if oom:
                parts.append(f"{len(oom)} OOMKilled")
            if restarting:
                max_restarts = max(p.get("restart_count", 0) for p in restarting)
                parts.append(f"max restarts: {max_restarts}")
            if not unhealthy and not oom:
                parts.append("all healthy")

            result["pod_state"] = "; ".join(parts)
        else:
            result["pod_state"] = f"No pods found for {service} (deployment may not exist)"
    except Exception as e:
        logger.debug(f"[pipeline_investigator] K8s check failed for {service}: {e}")

    # ── GitLab: recent MRs and commits ────────────────────────────────────────
    try:
        from src.integrations.gitlab.gitlab import get_repo_for_service

        repo_config = get_repo_for_service(service)
        if repo_config and repo_config.get("repo_url"):
            repo_url = repo_config["repo_url"]
            # Fetch recent commits/MRs via GitLab API
            result["recent_changes"] = _get_recent_changes(repo_url)
        else:
            result["recent_changes"] = f"No repo mapping found for {service}"
    except Exception as e:
        logger.debug(f"[pipeline_investigator] GitLab check failed for {service}: {e}")

    # ── Prometheus: error rate / latency (if available) ───────────────────────
    try:
        from src.integrations.metrics_provider import MetricsProvider

        mp = MetricsProvider()
        # Query error rate for the service
        error_rate = mp.query_instant(
            f'sum(rate(http_requests_total{{service="{service}",code=~"5.."}}[5m]))'
        )
        if error_rate and float(error_rate) > 0:
            result["metrics_summary"] = f"Error rate: {float(error_rate):.3f} req/s (5xx)"
    except Exception as e:
        logger.debug(f"[pipeline_investigator] metrics check failed for {service}: {e}")

    return result


def _get_recent_changes(repo_url: str) -> str:
    """Fetch recent merged MRs for a repo (last 7 days)."""
    try:
        import requests
        from urllib.parse import quote
        from src.core.config import resolve_gitlab_token
        from datetime import datetime, timezone, timedelta

        path = repo_url.replace("https://gitlab.com/", "").rstrip("/")
        pid = quote(path, safe="")
        headers = {"PRIVATE-TOKEN": resolve_gitlab_token(repo_url)}

        # Last 7 days of merged MRs
        since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        url = (
            f"https://gitlab.com/api/v4/projects/{pid}/merge_requests"
            f"?state=merged&order_by=merged_at&sort=desc&per_page=5&updated_after={quote(since, safe='')}"
        )
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            mrs = resp.json()
            if mrs:
                summaries = [
                    f"{mr.get('merged_at', '')[:10]}: {mr.get('title', '')[:50]}"
                    for mr in mrs[:3]
                ]
                return f"{len(mrs)} recent MRs: " + "; ".join(summaries)
            return "No merged MRs in last 7 days"
        return f"Could not fetch MRs (HTTP {resp.status_code})"
    except Exception as e:
        return f"MR lookup error: {str(e)[:60]}"


def _resolve_namespace_for_service(service: str) -> str:
    """Resolve the K8s namespace for a service. Falls back to DEFAULT_NAMESPACE."""
    try:
        from src.core.config import DEFAULT_NAMESPACE
        from src.core.service_context import get_namespace_for_service
        ns = get_namespace_for_service({}, service)
        return ns or DEFAULT_NAMESPACE
    except Exception:
        from src.core.config import DEFAULT_NAMESPACE
        return DEFAULT_NAMESPACE


def _follow_endpoint_signal(endpoint: str) -> dict:
    """Search GCP logs for a specific endpoint URL."""
    try:
        from src.integrations.gcp.gcp_logging import _query_logs
        from src.core.config import GCP_PROJECTS

        if GCP_PROJECTS:
            logs = _query_logs(
                project_id=GCP_PROJECTS[0],
                query_filter=f'httpRequest.requestUrl="{endpoint}"',
                severity="ERROR",
                limit=10,
            )
            if logs:
                # Try to extract service name from logs
                service = None
                for log in logs:
                    svc = log.get("resource", {}).get("labels", {}).get("service_name")
                    if svc:
                        service = svc
                        break
                return {"logs_summary": f"Found {len(logs)} error logs for {endpoint}", "service": service}
    except Exception as e:
        logger.debug(f"[pipeline_investigator] endpoint log search failed: {e}")

    return {}


def _search_similar_incidents(error_message: str) -> list[str]:
    """Search for similar past incidents using the error message."""
    try:
        from src.storage.similarity_store import search_similar
        results = search_similar(error_message, top_k=3)
        return [r.get("summary", str(r)[:100]) for r in results] if results else []
    except Exception as e:
        logger.debug(f"[pipeline_investigator] similarity search failed: {e}")
        return []


def _clean_service_name(service: str) -> str:
    """Clean a service name from LLM output.

    LLM sometimes returns names like "platform-api (analytics report service)" or "randf-service (backend)".
    Strip parenthetical descriptions and extra whitespace.
    Also try to extract just the K8s-style service name (lowercase, hyphenated).
    """
    import re
    if not service:
        return service
    # Remove anything in parentheses: "platform-api (analytics report service)" → "platform-api"
    cleaned = re.sub(r"\s*\(.*?\)\s*", "", service).strip()
    # Remove trailing punctuation
    cleaned = cleaned.rstrip(".,;:")
    # If still has spaces, take the first word (likely the actual service name)
    if " " in cleaned:
        # Try to find a hyphenated token (K8s service names are always hyphenated)
        parts = cleaned.split()
        for part in parts:
            if "-" in part and part.replace("-", "").isalnum():
                return part.lower()
        # Otherwise just take the first word
        cleaned = parts[0]
    return cleaned.strip()


def _resolve_service_from_registry(service_name: str) -> Optional[str]:
    """Resolve a service name against the service registry.

    Uses the existing resolve() function which does exact, fuzzy, and LLM matching.
    Returns the canonical registry name or None if not found.
    """
    try:
        from src.pipeline.service_registry import resolve
        from src.core.config import DEFAULT_NAMESPACE

        namespace = DEFAULT_NAMESPACE or "production"
        result = resolve(service_name, namespace)

        if result:
            canonical = result.get("canonical") or result.get("name") or result.get("k8s_name")
            if canonical:
                logger.info(f"[pipeline_investigator] registry resolved: '{service_name}' → '{canonical}'")
                return canonical

        logger.info(f"[pipeline_investigator] service '{service_name}' not found in registry")
        return None

    except Exception as e:
        logger.debug(f"[pipeline_investigator] registry lookup failed: {e}")
        return None


# ── Regression Detection ───────────────────────────────────────────────────────


def _detect_regression(
    project_path: str,
    ref: str,
    current_pipeline_id: int,
) -> RegressionInfo:
    """Check if pipeline was passing before. Detect flakiness."""
    history = fetch_pipeline_history(project_path, ref, limit=10)

    if not history:
        return RegressionInfo(was_passing_before=False, is_flaky=False)

    # Filter out the current pipeline
    past_runs = [p for p in history if p.get("id") != current_pipeline_id]

    if not past_runs:
        return RegressionInfo(was_passing_before=False, is_flaky=False)

    # Map results
    results = []
    last_green = None
    for run in past_runs:
        status = run.get("status", "unknown")
        results.append("pass" if status == "success" else "fail")
        if status == "success" and last_green is None:
            last_green = run

    was_passing = "pass" in results
    # Flaky = alternating pass/fail pattern (at least 2 passes and 2 fails in last 10)
    pass_count = results.count("pass")
    fail_count = results.count("fail")
    is_flaky = pass_count >= 2 and fail_count >= 2

    regression_commit = None
    if was_passing and last_green:
        # The commit after the last green is likely the regression
        green_idx = past_runs.index(last_green)
        if green_idx > 0:
            regression_run = past_runs[green_idx - 1]
            regression_commit = regression_run.get("sha", "")[:8]

    return RegressionInfo(
        was_passing_before=was_passing,
        last_green_pipeline_id=last_green.get("id") if last_green else None,
        last_green_date=last_green.get("created_at") if last_green else None,
        regression_commit=regression_commit,
        is_flaky=is_flaky,
        recent_results=results[:10],
    )


# ── Synthesis ──────────────────────────────────────────────────────────────────


def _synthesize_report(
    pipeline_info: dict,
    project_path: str,
    job_summaries: list[dict],
    failure_groups: list[tuple[FailureGroup, ExtractedSignals]],
    investigation_results: list[InvestigationResult],
    regression: RegressionInfo,
) -> Optional[PipelineFailureReport]:
    """Use LLM to synthesize all results into a final report."""
    try:
        llm = get_chat_llm()
        structured_llm = llm.with_structured_output(PipelineFailureReport)

        # Build pipeline URL
        pipeline_url = pipeline_info.get("web_url", f"https://gitlab.com/{project_path}/-/pipelines/{pipeline_info.get('id', '')}")

        # Format investigation results for prompt
        inv_text = _format_investigation_results(failure_groups, investigation_results)
        reg_text = _format_regression_info(regression)
        jobs_text = _format_job_summaries(job_summaries)

        messages = PIPELINE_SYNTHESIS_PROMPT.format_messages(
            pipeline_id=pipeline_info.get("id", ""),
            pipeline_url=pipeline_url,
            branch=pipeline_info.get("ref", ""),
            trigger=pipeline_info.get("source", "unknown"),
            commit_sha=pipeline_info.get("sha", "")[:8],
            commit_message="(see jobs)",
            commit_author="(see pipeline metadata)",
            created_at=pipeline_info.get("created_at", ""),
            failed_jobs_summary=jobs_text,
            investigation_results=inv_text,
            regression_info=reg_text,
        )

        report = structured_llm.invoke(messages)

        # Ensure pipeline metadata is set correctly (LLM might hallucinate)
        report.pipeline_id = pipeline_info.get("id", 0)
        report.pipeline_url = pipeline_url
        report.branch = pipeline_info.get("ref", "")
        report.trigger = pipeline_info.get("source", "unknown")
        report.commit = {
            "sha": pipeline_info.get("sha", ""),
            "message": "",
            "author": "",
        }

        # Merge regression info
        report.was_passing_before = regression.was_passing_before
        report.regression_commit = regression.regression_commit
        report.is_flaky = regression.is_flaky
        if regression.last_green_pipeline_id:
            report.last_green_pipeline = str(regression.last_green_pipeline_id)

        # Fix trace_url — build proper GCP Trace Explorer link from trace IDs
        # LLM often puts the endpoint URL here instead of the actual trace link
        report.trace_url = _build_trace_url(failure_groups)

        # Always collect evidence from investigation results (LLM may return empty/useless evidence)
        collected_evidence = _collect_evidence(investigation_results, failure_groups)
        if collected_evidence:
            report.evidence = collected_evidence

        return report

    except Exception as e:
        logger.error(f"[pipeline_investigator] synthesis failed: {e}")
        return None


def _build_trace_url(failure_groups: list[tuple[FailureGroup, ExtractedSignals]]) -> Optional[str]:
    """Build a proper GCP Trace Explorer URL from trace IDs in the failure groups."""
    from src.core.config import GCP_PROJECTS

    if not GCP_PROJECTS:
        return None

    project = GCP_PROJECTS[0]

    # Find the first trace ID from any failure group
    for group, signals in failure_groups:
        if group.trace_ids:
            tid = group.trace_ids[0]
            return f"https://console.cloud.google.com/traces/list?project={project}&tid={tid}"

    return None


def _collect_evidence(
    investigation_results: list[InvestigationResult],
    failure_groups: list[tuple[FailureGroup, ExtractedSignals]],
) -> list[dict]:
    """Collect all evidence items from investigation results into a flat list for the report."""
    evidence = []

    for inv in investigation_results:
        # Evidence from the full investigation
        if inv.evidence_items:
            for ev in inv.evidence_items:
                if isinstance(ev, dict) and (ev.get("summary") or ev.get("description") or ev.get("message")):
                    evidence.append(ev)

        # Add trace as evidence if found
        if inv.trace_found and inv.failing_service:
            has_trace = any(e.get("source") == "TRACE" for e in evidence)
            if not has_trace:
                evidence.append({
                    "source": "TRACE",
                    "signal_type": "distributed_trace",
                    "severity": "error",
                    "summary": f"Trace resolved to {inv.failing_service} with error at {inv.error_time or 'unknown time'}",
                    "service": inv.failing_service,
                })

        # Add RCA as evidence
        if inv.rca_summary:
            evidence.append({
                "source": "RCA",
                "signal_type": "root_cause_analysis",
                "severity": "critical",
                "summary": inv.rca_summary[:200],
                "service": inv.failing_service or "",
            })

        # Add pod state as evidence
        if inv.pod_state:
            evidence.append({
                "source": "K8S",
                "signal_type": "pod_status",
                "severity": "info",
                "summary": inv.pod_state[:150],
                "service": inv.failing_service or "",
            })

        # Add logs as evidence
        if inv.logs_summary:
            evidence.append({
                "source": "GCP",
                "signal_type": "log_analysis",
                "severity": "error",
                "summary": inv.logs_summary[:150],
                "service": inv.failing_service or "",
            })

        # Add code changes as evidence
        if inv.recent_changes:
            evidence.append({
                "source": "CODE",
                "signal_type": "recent_deployment",
                "severity": "warning",
                "summary": inv.recent_changes[:150],
                "service": inv.failing_service or "",
            })

    # Add pipeline log evidence from failure groups
    for group, signals in failure_groups:
        if group.endpoint and group.actual_status:
            evidence.append({
                "source": "PIPELINE",
                "signal_type": "test_failure",
                "severity": "error",
                "summary": f"{group.endpoint} returned HTTP {group.actual_status} (expected {group.expected_status or 200})",
                "service": group.probable_service or "",
            })

    # Deduplicate and limit
    seen = set()
    unique = []
    for ev in evidence:
        summary = ev.get("summary", "")
        if not summary:
            continue
        key = (ev.get("source", ""), summary[:50])
        if key not in seen:
            unique.append(ev)
            seen.add(key)

    logger.info(f"[pipeline_investigator] evidence collected: {len(unique)} items")
    return unique[:15]


def _follow_downstream_pipeline(bridge_jobs: list[dict]) -> Optional[tuple[str, int]]:
    """Extract downstream pipeline project and ID from bridge job responses.

    Bridge jobs have a 'downstream_pipeline' field with the triggered pipeline info.
    Returns (project_path, pipeline_id) or None.
    """
    for bridge in bridge_jobs:
        downstream = bridge.get("downstream_pipeline") or {}
        ds_id = downstream.get("id")
        ds_web_url = downstream.get("web_url", "")

        if ds_id and ds_web_url:
            # Extract project path from web_url: https://gitlab.com/org/project/-/pipelines/123
            import re
            match = re.search(r"gitlab\.com/(.+?)/-/pipelines/(\d+)", ds_web_url)
            if match:
                return match.group(1), int(match.group(2))

        # Try project field directly
        ds_project = downstream.get("project_id")
        if ds_id and not ds_web_url:
            # We have pipeline ID but not project path — can't follow without project
            logger.info(f"[pipeline_investigator] downstream pipeline {ds_id} found but no project path")

    return None


def _build_no_failure_report(pipeline_info: dict, project_path: str) -> PipelineFailureReport:
    """Build a report when no failed jobs are found (pipeline might have recovered)."""
    pipeline_url = pipeline_info.get("web_url", f"https://gitlab.com/{project_path}/-/pipelines/{pipeline_info.get('id', '')}")
    return PipelineFailureReport(
        pipeline_id=pipeline_info.get("id", 0),
        pipeline_url=pipeline_url,
        branch=pipeline_info.get("ref", ""),
        trigger=pipeline_info.get("source", "unknown"),
        commit={"sha": pipeline_info.get("sha", ""), "message": "", "author": ""},
        failed_jobs=[],
        failure_summary=f"Pipeline #{pipeline_info.get('id', '')} has no failed jobs. Current status: {pipeline_info.get('status', 'unknown')}",
        failure_type="none",
        confidence="high",
    )


def _build_failed_no_jobs_report(
    pipeline_info: dict,
    project_path: str,
    all_jobs: list[dict],
    skipped: list[dict],
    manual: list[dict],
) -> PipelineFailureReport:
    """Build a report when pipeline is 'failed' but no individual jobs have status=failed.

    This happens when:
    - A downstream/child pipeline failed
    - A manual job is blocking
    - A needs: dependency caused skips
    - An external gate/approval is pending
    """
    pipeline_url = pipeline_info.get("web_url", f"https://gitlab.com/{project_path}/-/pipelines/{pipeline_info.get('id', '')}")

    # Build explanation
    reasons = []
    if skipped:
        skipped_names = [j.get("name", "?") for j in skipped[:5]]
        reasons.append(f"{len(skipped)} jobs were skipped/canceled: {', '.join(skipped_names)}")
    if manual:
        manual_names = [j.get("name", "?") for j in manual[:5]]
        reasons.append(f"{len(manual)} manual jobs pending: {', '.join(manual_names)}")

    # Check for downstream pipeline triggers
    trigger_jobs = [j for j in all_jobs if j.get("name", "").startswith("trigger") or "downstream" in j.get("name", "").lower()]
    if trigger_jobs:
        for tj in trigger_jobs:
            if tj.get("status") in ("failed", "skipped"):
                reasons.append(f"Downstream trigger job '{tj.get('name')}' has status: {tj.get('status')}")

    if not reasons:
        reasons.append("Pipeline is marked 'failed' but no individual job reports failure. This may be due to a downstream pipeline failure, an external gate, or a pipeline configuration issue.")

    summary = (
        f"Pipeline #{pipeline_info.get('id', '')} is marked **failed** but has no failed jobs in its own scope.\n\n"
        + "\n".join(f"• {r}" for r in reasons)
        + "\n\nCheck the pipeline UI for downstream pipelines or manual gates that may be blocking."
    )

    return PipelineFailureReport(
        pipeline_id=pipeline_info.get("id", 0),
        pipeline_url=pipeline_url,
        branch=pipeline_info.get("ref", ""),
        trigger=pipeline_info.get("source", "unknown"),
        commit={"sha": pipeline_info.get("sha", ""), "message": "", "author": ""},
        failed_jobs=[],
        failure_summary=summary,
        failure_type="infra",
        confidence="medium",
        next_steps=[
            "Open the pipeline in GitLab UI and check for downstream/child pipeline failures",
            "Check if any manual jobs need approval to unblock the pipeline",
            "Verify pipeline configuration for missing needs: dependencies or trigger jobs",
        ],
    )


# ── Formatting Helpers ─────────────────────────────────────────────────────────


def _format_investigation_results(
    groups: list[tuple[FailureGroup, ExtractedSignals]],
    results: list[InvestigationResult],
) -> str:
    """Format investigation results for the synthesis prompt."""
    if not groups:
        return "No failure groups found."

    # Map results by group_id
    result_map = {r.group_id: r for r in results}

    lines = []
    for group, signals in groups:
        lines.append(f"--- Group: {group.group_id} ---")
        lines.append(f"Error: {group.error_message[:200]}")
        if group.endpoint:
            lines.append(f"Endpoint: {group.endpoint}")
        if group.actual_status:
            expected = f" (expected {group.expected_status})" if group.expected_status else ""
            lines.append(f"Status: {group.actual_status}{expected}")
        if group.trace_ids:
            lines.append(f"Trace IDs: {', '.join(group.trace_ids[:3])}")
        if group.probable_service:
            lines.append(f"Probable service: {group.probable_service}")
        if group.is_upstream_error:
            lines.append("⚠️ Upstream error detected (x-upstream-error: true)")

        # Investigation result
        inv = result_map.get(group.group_id)
        if inv:
            if inv.trace_found:
                lines.append(f"✅ Trace investigation: found failing service = {inv.failing_service}")
            if inv.logs_summary:
                lines.append(f"📋 Logs: {inv.logs_summary}")
            if inv.pod_state:
                lines.append(f"🔧 Pod state: {inv.pod_state}")
            if inv.recent_changes:
                lines.append(f"📝 Recent changes: {inv.recent_changes}")
            if inv.metrics_summary:
                lines.append(f"📊 Metrics: {inv.metrics_summary}")
            if inv.rca_summary:
                lines.append(f"🎯 ROOT CAUSE ANALYSIS: {inv.rca_summary}")
            if inv.root_service:
                lines.append(f"🔍 Root service (from dependency pivot): {inv.root_service}")
            if inv.fix_recommendation:
                lines.append(f"🔧 Fix: {inv.fix_recommendation}")
            if inv.dependency_root:
                lines.append(f"🔗 {inv.dependency_root}")
            if inv.evidence_items:
                lines.append(f"📎 EVIDENCE ({len(inv.evidence_items)} items):")
                for ev in inv.evidence_items[:8]:
                    sev = ev.get("severity", "info")
                    src = ev.get("source", "?")
                    sig = ev.get("signal_type", "")
                    summary = ev.get("summary", "")
                    lines.append(f"   [{src}] [{sev.upper()}] {sig}: {summary}")
            if inv.similar_incidents:
                lines.append(f"🔄 Similar incidents: {', '.join(inv.similar_incidents[:2])}")
            if inv.trace_note:
                lines.append(f"⚠️ {inv.trace_note}")
        lines.append("")

    return "\n".join(lines)


def _format_regression_info(regression: RegressionInfo) -> str:
    """Format regression info for the synthesis prompt."""
    lines = []
    if regression.was_passing_before:
        lines.append(f"✅ Pipeline WAS passing before")
        if regression.last_green_date:
            lines.append(f"Last green: {regression.last_green_date}")
        if regression.regression_commit:
            lines.append(f"Regression commit: {regression.regression_commit}")
    else:
        lines.append("❌ No recent successful pipeline found for this branch")

    if regression.is_flaky:
        lines.append("⚠️ FLAKY: Test shows intermittent pass/fail pattern")

    if regression.recent_results:
        lines.append(f"Recent history: {' → '.join(regression.recent_results[:8])}")

    return "\n".join(lines) if lines else "No regression data available."


def _format_job_summaries(job_summaries: list[dict]) -> str:
    """Format job summaries for the synthesis prompt."""
    if not job_summaries:
        return "No job data available."

    lines = []
    for job in job_summaries:
        status = "📋" if job.get("log_available") else "❌ no log"
        duration = f"{job.get('duration', 0):.0f}s" if job.get("duration") else "?"
        summary = job.get("summary", "")
        lines.append(f"• {job['name']} [{job.get('stage', '?')}] — {duration} {status}")
        if summary:
            lines.append(f"  → {summary}")

    return "\n".join(lines)
