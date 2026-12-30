"""GCP Cloud Trace and Cloud Logging search tool."""

import logging
import os
import time
import json
import requests
import google.auth
import google.auth.transport.requests
from langchain_core.tools import tool
from src.core.config import GCP_PROJECTS, GCP_TRACE_SCOPES

_logger = logging.getLogger(__name__)
_token_cache: dict = {"value": "", "expires_at": 0.0}
_TOKEN_TTL = 55 * 60  # refresh 5 min before 60-min expiry
_credentials = None


def _inject_irsa_creds() -> None:
    """Inject IRSA credentials into env so google-auth uses them instead of IMDS.

    The mounted WIF credentials.json fetches AWS creds from IMDS which returns
    the node role (can't assume sentinel). boto3 correctly uses the IRSA web
    identity token and gets sentinel role creds. We inject those into env vars
    so google-auth picks them up (it checks env vars before IMDS).
    """
    if not os.environ.get("AWS_WEB_IDENTITY_TOKEN_FILE"):
        _logger.debug("[gcp_auth] no AWS_WEB_IDENTITY_TOKEN_FILE, skipping IRSA injection (local dev)")
        return
    if os.environ.get("AWS_ACCESS_KEY_ID"):
        _logger.debug("[gcp_auth] AWS_ACCESS_KEY_ID already set, skipping re-injection")
        return
    try:
        import boto3
        session = boto3.Session()
        creds = session.get_credentials()
        if not creds:
            _logger.warning("[gcp_auth] boto3 returned no credentials")
            return
        frozen = creds.get_frozen_credentials()
        os.environ["AWS_ACCESS_KEY_ID"] = frozen.access_key
        os.environ["AWS_SECRET_ACCESS_KEY"] = frozen.secret_key
        if frozen.token:
            os.environ["AWS_SESSION_TOKEN"] = frozen.token
        _logger.info("[gcp_auth] IRSA creds injected into env for GCP WIF (role=sentinel)")
    except Exception as e:
        _logger.error(f"[gcp_auth] failed to inject IRSA creds: {e}")


def _get_token() -> str:
    global _credentials
    if time.time() < _token_cache["expires_at"]:
        return _token_cache["value"]
    try:
        if _credentials is None:
            _inject_irsa_creds()
            _logger.info("[gcp_auth] initializing google.auth.default credentials")
            _credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
        _credentials.refresh(google.auth.transport.requests.Request())
        token = _credentials.token
        _logger.info(f"[gcp_auth] GCP token refreshed, expires={getattr(_credentials, 'expiry', 'unknown')}")
    except Exception as e:
        _logger.error(f"[gcp_auth] GCP auth failed: {e}")
        # Reset so next call re-injects fresh IRSA creds (handles token expiry)
        _credentials = None
        os.environ.pop("AWS_ACCESS_KEY_ID", None)
        os.environ.pop("AWS_SECRET_ACCESS_KEY", None)
        os.environ.pop("AWS_SESSION_TOKEN", None)
        raise RuntimeError(f"GCP auth failed: {e}")
    if not token:
        raise RuntimeError("GCP auth returned empty access token")
    _token_cache["value"] = token
    _token_cache["expires_at"] = time.time() + _TOKEN_TTL
    return token


def _reset_token() -> None:
    _token_cache["expires_at"] = 0.0


def _headers() -> dict:
    return {"Authorization": f"Bearer {_get_token()}"}


def _safe_get(url: str, **kwargs) -> requests.Response:
    try:
        resp = requests.get(url, headers=_headers(), timeout=25, **kwargs)

        if resp.status_code in (401, 403):
            _reset_token()
            resp = requests.get(url, headers=_headers(), timeout=25, **kwargs)

        return resp

    except Exception:
        _reset_token()
        return requests.get(url, headers=_headers(), timeout=15, **kwargs)


def _safe_post(url: str, **kwargs) -> requests.Response:
    try:
        resp = requests.post(url, headers=_headers(), timeout=15, **kwargs)

        if resp.status_code in (401, 403):
            _reset_token()
            resp = requests.post(url, headers=_headers(), timeout=15, **kwargs)

        return resp

    except Exception:
        _reset_token()
        return requests.post(url, headers=_headers(), timeout=15, **kwargs)


def _parse_spans(raw_spans: list) -> tuple[list, list]:
    spans = []
    failed_services = []

    for span in raw_spans:
        labels = span.get("labels", {})
        attrs = span.get("attributes", {}).get("attributeMap", {})
        if attrs:
            labels = {k: v.get("stringValue", {}).get("value", str(v)) for k, v in attrs.items()}

        service = (
            labels.get("service.name")
            or labels.get("g.co/r/generic_task/job")
            or span.get("displayName", {}).get("value", "")
            or span.get("name", "unknown")
        )
        http_status = labels.get("/http/status_code", labels.get("http.status_code", ""))
        grpc_status = labels.get("rpc.grpc.status_code", labels.get("/grpc/status_code", ""))
        grpc_error_msg = labels.get("grpc.error_message", labels.get("grpc.error_name", ""))

        has_error = bool(labels.get("error", "")) or str(http_status).startswith("5")

        # gRPC error: any status code > 0 is an error (0 = OK)
        if grpc_status and str(grpc_status) not in ("", "0"):
            has_error = True
        if grpc_error_msg:
            has_error = True

        status_obj = span.get("status", {})
        if status_obj.get("code") == 2:
            has_error = True

        span_info = {
            "service": service,
            "name": span.get("displayName", {}).get("value", "") or span.get("name", ""),
            "span_id": span.get("spanId", ""),
            "parent_span_id": span.get("parentSpanId", ""),
            "start_time": span.get("startTime", ""),
            "end_time": span.get("endTime", ""),
            "status": "ERROR" if has_error else "OK",
            "http_status": http_status,
            "grpc_status": grpc_status,
            "grpc_error": grpc_error_msg,
            "http_target": labels.get("http.target", labels.get("http.url", "")),
            "db_system": labels.get("db.system", ""),
            "db_statement": labels.get("db.statement", ""),
            "cluster": labels.get("cluster", ""),
            "namespace": labels.get("k8s.namespace.name", ""),
            "host": labels.get("host.name", ""),
            "peer": labels.get("net.peer.name", ""),
            "rpc_method": labels.get("rpc.method", ""),
            "rpc_service": labels.get("rpc.service", ""),
            "labels": labels,
        }
        spans.append(span_info)
        if has_error:
            failed_services.append(span_info)

    return spans, failed_services


def _fetch_trace_v1(project: str, trace_id: str) -> dict | None:
    resp = _safe_get(f"https://cloudtrace.googleapis.com/v1/projects/{project}/traces/{trace_id}")
    if resp.status_code != 200:
        return None
    raw_spans = resp.json().get("spans", [])
    if not raw_spans:
        return None
    spans, failed = _parse_spans(raw_spans)
    return {"project": project, "scope": None, "trace_id": trace_id, "total_spans": len(spans), "spans": spans, "failed_services": failed}


def _fetch_trace_v2(project: str, scope: str, trace_id: str) -> dict | None:
    resp = _safe_get(f"https://cloudtrace.googleapis.com/v2/projects/{project}/traces/{trace_id}:listSpans")
    if resp.status_code != 200:
        return None
    raw_spans = resp.json().get("spans", [])
    if not raw_spans:
        return None
    spans, failed = _parse_spans(raw_spans)
    return {"project": project, "scope": scope, "trace_id": trace_id, "total_spans": len(spans), "spans": spans, "failed_services": failed}


def get_trace_details(trace_id: str) -> dict:
    searched = []
    # Try v1 first — works reliably for this project
    for project in GCP_PROJECTS:
        result = _fetch_trace_v1(project, trace_id)
        if result:
            return result
        searched.append(f"{project} (v1)")

    # Fallback to v2 (richer span attributes if available)
    for project in GCP_PROJECTS:
        for scope in GCP_TRACE_SCOPES:
            result = _fetch_trace_v2(project, scope, trace_id)
            if result:
                return result
            searched.append(f"{project}/{scope} (v2)")

    return {"project": None, "scope": None, "trace_id": trace_id, "total_spans": 0, "spans": [], "failed_services": [], "error": f"Trace not found. Searched: {', '.join(searched)}"}


def get_error_logs(project: str, trace_id: str, service_name: str = None, limit: int = 20) -> list[dict]:
    log_filter = f'trace="projects/{project}/traces/{trace_id}" AND severity>=ERROR'
    if service_name:
        log_filter += f' AND resource.labels.service_name="{service_name}"'

    resp = _safe_post("https://logging.googleapis.com/v2/entries:list", json={
        "resourceNames": [f"projects/{project}"],
        "filter": log_filter,
        "orderBy": "timestamp desc",
        "pageSize": limit,
    })
    if resp.status_code != 200:
        return []

    results = []
    for entry in resp.json().get("entries", []):
        resource_labels = entry.get("resource", {}).get("labels", {})
        payload = entry.get("textPayload", "") or entry.get("jsonPayload", {})
        results.append({
            "service": resource_labels.get("service_name", resource_labels.get("container_name", "unknown")),
            "severity": entry.get("severity", ""),
            "timestamp": entry.get("timestamp", ""),
            "message": payload if isinstance(payload, str) else json.dumps(payload, indent=2),
            "trace_id": trace_id,
        })
    return results


def list_recent_trace_ids(
    service_name: str,
    project: str = "",
    minutes_back: int = 60,
    limit: int = 5,
) -> list[str]:
    """List recent trace IDs for a service using Cloud Trace v1 ListTraces API.

    Searches for traces where the service appears as a span label.
    Returns up to `limit` trace IDs, most recent first.
    """
    from datetime import datetime, timedelta, timezone
    projects = [project] if project else GCP_PROJECTS
    now = datetime.now(timezone.utc)
    start = (now - timedelta(minutes=minutes_back)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    trace_ids: list[str] = []
    for proj in projects:
        # v1 ListTraces with filter on span label
        url = (
            f"https://cloudtrace.googleapis.com/v1/projects/{proj}/traces"
            f"?startTime={start}&endTime={end}"
            f"&filter=+label:service.name:{service_name}"
            f"&pageSize={limit}&orderBy=start desc"
        )
        try:
            resp = _safe_get(url)
            if resp.status_code != 200:
                # Try with root span name filter as fallback
                url2 = (
                    f"https://cloudtrace.googleapis.com/v1/projects/{proj}/traces"
                    f"?startTime={start}&endTime={end}"
                    f"&filter=root:{service_name}"
                    f"&pageSize={limit}&orderBy=start desc"
                )
                resp = _safe_get(url2)
                if resp.status_code != 200:
                    continue
            traces = resp.json().get("traces", [])
            for t in traces:
                tid = t.get("traceId", "")
                if tid and tid not in trace_ids:
                    trace_ids.append(tid)
            if len(trace_ids) >= limit:
                break
        except Exception:
            continue
    return trace_ids[:limit]


def _format_trace_output(trace_details: dict) -> str:
    if trace_details.get("error"):
        return trace_details["error"]

    project = trace_details["project"]
    scope = trace_details.get("scope")
    trace_id = trace_details["trace_id"]
    spans = trace_details["spans"]
    failed = trace_details["failed_services"]

    # Learn dependency edges from this live trace
    try:
        from src.integrations.knowledge_graph.dependency_core import learn_from_runtime_trace

        ordered_services = []
        for span in spans:
            svc = span.get("service", "")
            if svc and svc != "unknown" and svc not in ordered_services:
                ordered_services.append(svc)

        for i in range(len(ordered_services) - 1):
            source = ordered_services[i]
            target = ordered_services[i + 1]

            endpoint = ""
            method   = ""
            protocol = "unknown"

            for span in spans:
                if span.get("service") != source:
                    continue
                if span.get("rpc_service") and span.get("rpc_method"):
                    endpoint = f"{span.get('rpc_service')}/{span.get('rpc_method')}"
                    method   = span.get("rpc_method", "")
                    protocol = "grpc"
                    break
                if span.get("http_target"):
                    endpoint = span.get("http_target", "")
                    method   = "HTTP"
                    protocol = "http"
                    break

            learn_from_runtime_trace(
                source_service=source,
                target_service=target,
                endpoint=endpoint,
                method=method,
                protocol=protocol,
                trace_id=trace_id,
            )
    except Exception:
        pass

    parts = [f"Trace ID: {trace_id}", f"Project: {project}"]
    if scope:
        parts.append(f"Trace Scope: {scope}")
    parts.append(f"Total spans: {trace_details['total_spans']}")

    # Surface trace time window at the top — all subsequent log/metric queries must use these timestamps
    all_times = [s["start_time"] for s in spans if s.get("start_time")]
    if all_times:
        trace_start = sorted(all_times)[0]
        trace_end = sorted([s["end_time"] for s in spans if s.get("end_time")])[-1]
        parts.append(f"\n*** TRACE TIME WINDOW ***")
        parts.append(f"Trace start: {trace_start}")
        parts.append(f"Trace end:   {trace_end}")
        parts.append(f"Use these timestamps for ALL subsequent log and metric queries — NOT current time.")
        parts.append(f"*************************")

    parts.append("\n--- Call Chain ---")
    for span in spans:
        icon = "💥" if span["status"] == "ERROR" else "✅"
        line = f"{icon} {span['service']} ({span['name']})"
        if span["http_status"]:
            line += f" [HTTP {span['http_status']}]"
        if span.get("grpc_status") and str(span["grpc_status"]) != "0":
            line += f" [gRPC {span['grpc_status']}]"
        if span.get("grpc_error"):
            line += f" — {span['grpc_error']}"
        if span["http_target"]:
            line += f" → {span['http_target']}"
        if span.get("rpc_service") and span.get("rpc_method"):
            line += f" [{span['rpc_service']}/{span['rpc_method']}]"
        if span["db_system"]:
            line += f" [{span['db_system']}]"
            if span["db_statement"]:
                line += f" {span['db_statement'][:100]}"
        line += f" - {span['status']}"
        parts.append(line)

    # Surface slowest span prominently
    def _duration_ms(span):
        try:
            from datetime import datetime, timezone
            s = datetime.fromisoformat(span["start_time"].replace("Z", "+00:00"))
            e = datetime.fromisoformat(span["end_time"].replace("Z", "+00:00"))
            return (e - s).total_seconds() * 1000
        except Exception:
            return 0

    def _is_external(span: dict) -> bool:
        labels = span.get("labels", {})
        # g.co/r/generic_node/* keys are set by GCP for non-k8s workloads
        if any(k.startswith("g.co/r/generic_node/") for k in labels):
            return True
        # external hostname in http path
        path = labels.get("http_request.path", "") or labels.get("http.url", "")
        if path and path.startswith(("https://", "http://")):
            if not any(internal in path for internal in ("svc.cluster", "localhost", "127.0.0.1")):
                return True
        return False

    spans_with_duration = [(s, _duration_ms(s)) for s in spans if s.get("start_time") and s.get("end_time")]
    if spans_with_duration:
        slowest_span, slowest_ms = max(spans_with_duration, key=lambda x: x[1])
        is_ext = _is_external(slowest_span)
        parts.append(f"\n*** SLOWEST SPAN ***")
        parts.append(f"Service: {slowest_span['service']}")
        parts.append(f"Name: {slowest_span['name']}")
        parts.append(f"Duration: {slowest_ms/1000:.3f}s")
        parts.append(f"External: {'YES — this is an external service outside this cluster' if is_ext else 'NO — internal service'}")
        if slowest_span.get("http_target"):
            parts.append(f"Target: {slowest_span['http_target']}")
        if slowest_span.get("peer"):
            parts.append(f"Peer: {slowest_span['peer']}")
        peer_label = slowest_span["labels"].get("net.peer.name") or slowest_span["labels"].get("http_request.path", "")
        if peer_label:
            parts.append(f"External target: {peer_label}")
        parts.append(f"*********************")

    parts.append("\n--- Timing ---")
    for span in spans:
        parts.append(f"  {span['name']}: {span['start_time']} → {span['end_time']}")

    infra = set()
    for span in spans:
        for key in ["cluster", "namespace", "host", "peer"]:
            if span[key]:
                infra.add(f"{key.title()}: {span[key]}")
    if infra:
        parts.append("\n--- Infrastructure ---")
        for s in sorted(infra):
            parts.append(f"  {s}")

    if failed:
        parts.append(f"\n--- Failed Services ({len(failed)}) ---")
        for svc in failed:
            parts.append(f"\nService: {svc['service']}")
            parts.append(f"Span: {svc['name']}")
            if svc['http_status']:
                parts.append(f"HTTP Status: {svc['http_status']}")
            if svc.get('grpc_status'):
                parts.append(f"gRPC Status: {svc['grpc_status']}")
            if svc.get('grpc_error'):
                parts.append(f"gRPC Error: {svc['grpc_error']}")
            if svc.get('rpc_service') and svc.get('rpc_method'):
                parts.append(f"RPC: {svc['rpc_service']}/{svc['rpc_method']}")
            if svc["http_target"]:
                parts.append(f"Target: {svc['http_target']}")
            if svc.get("peer"):
                parts.append(f"Peer: {svc['peer']}")
            logs = get_error_logs(project, trace_id, svc["service"])
            if logs:
                parts.append(f"Error Logs ({len(logs)}):")
                for log in logs:
                    parts.append(f"  [{log['severity']}] [{log['timestamp']}] {log['message'][:500]}")
            else:
                parts.append("No error logs found for this service.")
    else:
        parts.append("\n--- No failed spans detected ---")
        logs = get_error_logs(project, trace_id)
        if not logs:
            # Fallback: check BQ for error logs correlated to this trace
            # Cloud Logging API sometimes misses logs that BQ has (retention, rate limits)
            try:
                from src.integrations.gcp.bigquery_logs import fetch_trace_logs
                bq_logs = fetch_trace_logs(trace_id, max_rows=500)
                if bq_logs:
                    bq_errors = [
                        l for l in bq_logs
                        if (l.get("severity") or "").upper() in ("ERROR", "CRITICAL", "ALERT", "EMERGENCY")
                    ]
                    if bq_errors:
                        logs = [
                            {
                                "service": l.get("container_name", "unknown"),
                                "severity": l.get("severity", "ERROR"),
                                "timestamp": l.get("timestamp", ""),
                                "message": l.get("message", "")[:500],
                            }
                            for l in bq_errors[:30]
                        ]
                        _logger.info(f"[trace] BQ fallback found {len(logs)} error logs (Cloud Logging returned 0)")
            except Exception as bq_e:
                _logger.debug(f"[trace] BQ error log fallback failed (non-critical): {bq_e}")
        if logs:
            parts.append(f"\n*** SILENT ERRORS DETECTED ({len(logs)}) — spans OK but logs show errors ***")
            for log in logs:
                parts.append(f"  [{log['service']}] [{log['severity']}] [{log['timestamp']}] {log['message'][:500]}")
        else:
            parts.append("No error logs found for this trace.")

    return "\n".join(parts)


@tool
def search_gcp_traces(trace_id: str) -> str:
    """Search GCP Cloud Trace and Cloud Logging for a given trace ID.
    Use this when the user provides a trace ID or asks about an error/alert
    in their microservices. Returns the call chain, failed services, and error logs."""
    try:
        return _format_trace_output(get_trace_details(trace_id))
    except Exception as e:
        return f"GCP trace lookup failed: {e}"


@tool
def get_trace_logs(trace_id: str, severity: str = "any", service_name: str = "", limit: int = 50) -> str:
    """Fetch ALL logs associated with a trace ID — not just errors.
    Use this after search_gcp_traces to get the full log picture for a trace.
    Shows info, warnings, debug messages, latency details — everything logged during that request.
    Args:
        trace_id: the GCP trace ID
        severity: 'any' (all logs), 'ERROR', 'WARNING', 'INFO', 'DEBUG', or 'ERROR+WARNING'
        service_name: optional — filter to a specific service within the trace
        limit: max log entries
    Use this when:
    - Trace shows all OK but you suspect a silent issue
    - You want to see what each service logged during the request
    - You need debug/info level details, not just errors
    """
    # First find which project has this trace
    trace_details = get_trace_details(trace_id)
    project = trace_details.get("project")
    if not project:
        # Try all projects
        for p in GCP_PROJECTS:
            project = p
            break
    if not project:
        return "Could not determine GCP project for this trace."

    log_filter = f'trace="projects/{project}/traces/{trace_id}"'

    severity = severity.strip().upper()
    if severity == "ERROR+WARNING":
        log_filter += " AND (severity=ERROR OR severity=WARNING)"
    elif severity != "ANY" and severity:
        log_filter += f" AND severity>={severity}"

    if service_name:
        log_filter += (
            f' AND (resource.labels.container_name="{service_name}"'
            f' OR resource.labels.service_name="{service_name}")'
        )

    resp = _safe_post("https://logging.googleapis.com/v2/entries:list", json={
        "resourceNames": [f"projects/{project}"],
        "filter": log_filter,
        "orderBy": "timestamp asc",
        "pageSize": limit,
    })
    if resp.status_code != 200:
        return f"Log query failed: HTTP {resp.status_code}"

    entries = resp.json().get("entries", [])
    if not entries:
        svc_note = f" for {service_name}" if service_name else ""
        return f"No logs found for trace {trace_id}{svc_note} (severity: {severity or 'any'})."

    # Group by service, show chronologically
    parts = [f"Logs for trace {trace_id} ({len(entries)} entries, severity: {severity or 'any'}):"]

    by_service: dict[str, list] = {}
    for entry in entries:
        labels = entry.get("resource", {}).get("labels", {})
        svc = labels.get("container_name") or labels.get("service_name") or "unknown"
        payload = entry.get("textPayload", "") or entry.get("jsonPayload", {})
        msg = payload if isinstance(payload, str) else json.dumps(payload, indent=2)

        http_req = entry.get("httpRequest", {})
        latency = http_req.get("latency", "") if http_req else ""

        by_service.setdefault(svc, []).append({
            "timestamp": entry.get("timestamp", ""),
            "severity": entry.get("severity", "?"),
            "message": msg[:500],
            "latency": latency,
            "http_status": http_req.get("status", "") if http_req else "",
            "http_url": http_req.get("requestUrl", "") if http_req else "",
        })

    for svc, logs in sorted(by_service.items()):
        parts.append(f"\n--- {svc} ({len(logs)} logs) ---")
        for log in logs:
            line = f"  [{log['severity']}] {log['timestamp']}"
            if log["latency"]:
                line += f" ({log['latency']})"
            if log["http_url"]:
                line += f" {log['http_url']} [{log['http_status']}]"
            line += f"\n  {log['message']}"
            parts.append(line)

    return "\n".join(parts)
