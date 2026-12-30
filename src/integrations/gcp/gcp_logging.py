"""GCP Cloud Logging tools — flexible log queries, error trends, latency analysis."""

import json
from datetime import datetime, timedelta, timezone
from langchain_core.tools import tool
from src.integrations.gcp.gcp_traces import _safe_post
from src.security.input_validator import InputValidator
from src.integrations.resilience import with_retry, with_circuit_breaker
from src.common.error_handling import handle_gcp_error
from src.common.logger import get_logger

logger = get_logger()


def _build_time_filter(time_range: str) -> str:
    """Convert human-readable time range to GCP log filter timestamp.
    Supports: '5m', '30m', '1h', '6h', '1d', '3d', '7d', or ISO timestamp.
    """
    now = datetime.now(timezone.utc)
    time_range = time_range.strip().lower()

    units = {"m": "minutes", "h": "hours", "d": "days"}
    for suffix, unit in units.items():
        if time_range.endswith(suffix):
            try:
                value = int(time_range[:-1])
                start = now - timedelta(**{unit: value})
                return f'timestamp>"{start.isoformat()}"'
            except ValueError:
                pass

    if "t" in time_range or "-" in time_range:
        try:
            start_dt = datetime.fromisoformat(time_range.replace("Z", "+00:00"))
            end_dt = start_dt + timedelta(hours=1)
            return f'timestamp>"{start_dt.isoformat()}" AND timestamp<"{end_dt.isoformat()}"'
        except ValueError:
            pass

    start = now - timedelta(hours=1)
    return f'timestamp>"{start.isoformat()}"'


@with_retry(max_attempts=2, timeout=20.0)
@with_circuit_breaker(failure_threshold=5, recovery_timeout=60)
def _query_logs_with_retry(project_id: str, log_filter: str, limit: int = 50) -> dict:
    """Execute a GCP Cloud Logging query with retry and circuit breaker."""
    resp = _safe_post(
        "https://logging.googleapis.com/v2/entries:list",
        json={
            "resourceNames": [f"projects/{project_id}"],
            "filter": log_filter,
            "orderBy": "timestamp asc",
            "pageSize": limit,
        },
    )
    if resp.status_code != 200:
        raise Exception(f"GCP API returned {resp.status_code}: {resp.text[:200]}")
    return resp.json()


def _query_logs(project_id: str, log_filter: str, limit: int = 50) -> list[dict]:
    """Execute a GCP Cloud Logging query."""
    try:
        result = _query_logs_with_retry(project_id, log_filter, limit)
        return result.get("entries", [])
    except Exception as e:
        logger.error(f"[gcp] Query failed: {str(e)[:100]}")
        return [{"error": str(e)[:200]}]


def _format_entries(entries: list[dict], group_by_service: bool = True) -> str:
    """Format log entries for display."""
    if not entries:
        return "No log entries found."

    if entries and "error" in entries[0]:
        return f"Query failed: {entries[0]['error']}"

    if group_by_service:
        by_service: dict[str, list] = {}
        for entry in entries:
            labels = entry.get("resource", {}).get("labels", {})
            svc = labels.get("container_name") or labels.get("service_name") or "unknown"
            payload = entry.get("textPayload", "") or json.dumps(entry.get("jsonPayload", {}), indent=2)
            by_service.setdefault(svc, []).append({
                "timestamp": entry.get("timestamp", ""),
                "severity": entry.get("severity", ""),
                "message": payload[:500] if isinstance(payload, str) else str(payload)[:500],
                "trace": entry.get("trace", ""),
                "http_request": entry.get("httpRequest", {}),
            })

        parts = []
        for svc, logs in sorted(by_service.items()):
            parts.append(f"\n--- {svc} ({len(logs)} entries) ---")
            for log in logs[:30]:
                line = f"  [{log['severity']}] {log['timestamp']}"
                http = log.get("http_request", {})
                if http:
                    latency = http.get("latency", "")
                    status = http.get("status", "")
                    method = http.get("requestMethod", "")
                    url = http.get("requestUrl", "")
                    if latency or status:
                        line += f"\n  {method} {url} → {status} ({latency})"
                line += f"\n  {log['message']}"
                if log["trace"]:
                    line += f"\n  trace: {log['trace'].split('/')[-1]}"
                parts.append(line)
        return "\n".join(parts)
    else:
        parts = []
        for entry in entries[:30]:
            labels = entry.get("resource", {}).get("labels", {})
            svc = labels.get("container_name") or labels.get("service_name") or "unknown"
            payload = entry.get("textPayload", "") or json.dumps(entry.get("jsonPayload", {}), indent=2)
            parts.append(
                f"[{entry.get('severity', '?')}] {entry.get('timestamp', '?')} | {svc}\n"
                f"  {str(payload)[:400]}"
            )
        return "\n".join(parts)


@tool
def search_gcp_error_logs(
    project_id: str,
    service_name: str = "",
    time_range: str = "1h",
    end_time: str = "",
    limit: int = 30,
) -> str:
    """Search GCP Cloud Logging for error logs in a project.
    Args:
        project_id: GCP project ID (e.g. my-gcp-project-prod)
        service_name: optional service/container name to filter
        time_range: how far back to search, OR ISO 8601 start time.
                   Examples: '5m', '30m', '1h', '6h', '1d', '3d', '7d',
                   or '2025-05-11T18:00:00Z' for historical queries.
        end_time: optional ISO 8601 end time. If provided with ISO start_time,
                  queries the exact window. E.g. '2025-05-11T23:00:00Z'.
        limit: max log entries to return
    """
    if not InputValidator.validate_gcp_project_id(project_id):
        return f"Error: Invalid GCP project ID format."
    if service_name and not InputValidator.validate_service_name(service_name):
        return f"Error: Invalid service name format."
    if limit < 1 or limit > 100:
        limit = 30
    
    if end_time and ("T" in time_range or "-" in time_range):
        try:
            start_dt = datetime.fromisoformat(time_range.replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00"))
            time_filter = f'timestamp>"{start_dt.isoformat()}" AND timestamp<"{end_dt.isoformat()}"'
        except ValueError:
            time_filter = _build_time_filter(time_range)
    else:
        time_filter = _build_time_filter(time_range)

    log_filter = f"{time_filter} AND severity>=ERROR"
    if service_name:
        log_filter += (
            f' AND (resource.labels.container_name="{service_name}"'
            f' OR resource.labels.service_name="{service_name}"'
            f' OR labels.k8s-pod/app_kubernetes_io/name="{service_name}"'
            f' OR jsonPayload.type="{service_name}")'
        )

    if not InputValidator.validate_gcp_log_filter(log_filter):
        return f"Error: Invalid log filter format."

    try:
        entries = _query_logs(project_id, log_filter, limit)
    except Exception as e:
        error_ctx = handle_gcp_error(e, f"Searching errors in {project_id}")
        logger.error(f"[gcp] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"
    
    window = f"{time_range} -> {end_time}" if end_time else f"last {time_range}"
    header = f"Error logs from {project_id} ({window})"
    if service_name:
        header += f" for {service_name}"
    return f"{header}:\n{_format_entries(entries)}"


@tool
def search_gcp_logs(
    project_id: str,
    service_name: str = "",
    severity: str = "any",
    time_range: str = "1h",
    custom_filter: str = "",
    limit: int = 30,
) -> str:
    """Search GCP Cloud Logging with flexible filters. More powerful than search_gcp_error_logs.
    Args:
        project_id: GCP project ID (e.g. my-gcp-project-prod)
        service_name: optional service/container name to filter
        severity: 'any', 'ERROR', 'WARNING', 'INFO', 'DEBUG', or 'ERROR+WARNING' for both
        time_range: how far back. Examples: '5m', '30m', '1h', '6h', '1d', '3d', '7d'.
                   Also accepts ISO 8601 timestamp as start time, e.g. '2026-04-27T08:13:00Z'
        custom_filter: additional GCP log filter expression (advanced)
        limit: max entries to return
    Use this for:
    - Checking all logs (not just errors) for a service
    - Searching logs in a specific time window
    - Finding warnings that might indicate issues before they become errors
    - Custom log queries
    """
    if not InputValidator.validate_gcp_project_id(project_id):
        return f"Error: Invalid GCP project ID format."
    if service_name and not InputValidator.validate_service_name(service_name):
        return f"Error: Invalid service name format."
    if limit < 1 or limit > 100:
        limit = 30
    
    time_filter = _build_time_filter(time_range)
    log_filter = time_filter

    severity = severity.strip().upper()
    if severity == "ERROR+WARNING":
        log_filter += " AND (severity=ERROR OR severity=WARNING)"
    elif severity != "ANY" and severity:
        log_filter += f" AND severity>={severity}"

    if service_name:
        log_filter += (
            f' AND (resource.labels.container_name="{service_name}"'
            f' OR resource.labels.service_name="{service_name}"'
            f' OR labels.k8s-pod/app_kubernetes_io/name="{service_name}"'
            f' OR jsonPayload.type="{service_name}")'
        )
    
    if custom_filter and InputValidator.validate_gcp_log_filter(custom_filter):
        log_filter += f" AND ({custom_filter})"
    elif custom_filter:
        return f"Error: Invalid custom filter format."

    if not InputValidator.validate_gcp_log_filter(log_filter):
        return f"Error: Invalid log filter format."

    try:
        entries = _query_logs(project_id, log_filter, limit)
    except Exception as e:
        error_ctx = handle_gcp_error(e, f"Searching logs in {project_id}")
        logger.error(f"[gcp] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"
    
    header = f"Logs from {project_id} (last {time_range}, severity: {severity or 'any'})"
    if service_name:
        header += f" for {service_name}"
    return f"{header}:\n{_format_entries(entries)}"


@tool
def analyze_gcp_latency(
    project_id: str,
    service_name: str = "",
    time_range: str = "1h",
    limit: int = 50,
) -> str:
    """Analyze API latency from GCP Cloud Logging HTTP request logs.
    Finds slow API calls, shows which endpoints are taking the most time.
    Args:
        project_id: GCP project ID
        service_name: optional service name to filter
        time_range: how far back. Examples: '5m', '30m', '1h', '6h', '1d', '3d'
        limit: max entries to analyze
    Use this when the user asks about slow APIs, latency issues, or performance problems.
    """
    if not InputValidator.validate_gcp_project_id(project_id):
        return f"Error: Invalid GCP project ID format."
    if service_name and not InputValidator.validate_service_name(service_name):
        return f"Error: Invalid service name format."
    if limit < 1 or limit > 100:
        limit = 50
    
    time_filter = _build_time_filter(time_range)
    log_filter = f'{time_filter} AND httpRequest.latency!=""'
    if service_name:
        log_filter += (
            f' AND (resource.labels.container_name="{service_name}"'
            f' OR resource.labels.service_name="{service_name}"'
            f' OR labels.k8s-pod/app_kubernetes_io/name="{service_name}")'
        )

    if not InputValidator.validate_gcp_log_filter(log_filter):
        return f"Error: Invalid log filter format."

    try:
        entries = _query_logs(project_id, log_filter, limit)
    except Exception as e:
        error_ctx = handle_gcp_error(e, f"Analyzing latency in {project_id}")
        logger.error(f"[gcp] {error_ctx.message}")
        return f"Error: {error_ctx.user_message}"
    
    if not entries:
        return f"No HTTP request logs with latency data found in {project_id} (last {time_range})."
    if "error" in entries[0]:
        return f"Query failed: {entries[0]['error']}"

    by_endpoint: dict[str, list] = {}
    for entry in entries:
        http = entry.get("httpRequest", {})
        if not http:
            continue
        latency_str = http.get("latency", "0s")
        try:
            latency_sec = float(latency_str.rstrip("s"))
        except (ValueError, AttributeError):
            continue

        method = http.get("requestMethod", "?")
        url = http.get("requestUrl", "?")
        status = http.get("status", "?")
        import re
        normalized = re.sub(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', '{id}', url)
        normalized = re.sub(r'/\d+', '/{id}', normalized)
        endpoint_key = f"{method} {normalized}"

        labels = entry.get("resource", {}).get("labels", {})
        svc = labels.get("container_name") or labels.get("service_name") or "unknown"

        by_endpoint.setdefault(endpoint_key, []).append({
            "latency": latency_sec,
            "status": status,
            "service": svc,
            "timestamp": entry.get("timestamp", ""),
            "url": url,
        })

    if not by_endpoint:
        return f"No HTTP requests with latency found in {project_id} (last {time_range})."

    endpoint_stats = []
    for endpoint, calls in by_endpoint.items():
        latencies = [c["latency"] for c in calls]
        endpoint_stats.append({
            "endpoint": endpoint,
            "count": len(calls),
            "avg": sum(latencies) / len(latencies),
            "max": max(latencies),
            "min": min(latencies),
            "p95": sorted(latencies)[int(len(latencies) * 0.95)] if len(latencies) > 1 else latencies[0],
            "service": calls[0]["service"],
            "errors": sum(1 for c in calls if str(c["status"]).startswith(("4", "5"))),
            "calls": calls,
        })

    endpoint_stats.sort(key=lambda x: x["avg"], reverse=True)

    parts = [f"API Latency Analysis — {project_id} (last {time_range}):\n"]
    parts.append(f"{'Endpoint':<60} {'Count':>5} {'Avg':>8} {'P95':>8} {'Max':>8} {'Errors':>6}")
    parts.append("-" * 100)

    for stat in endpoint_stats[:20]:
        parts.append(
            f"{stat['endpoint'][:60]:<60} {stat['count']:>5} "
            f"{stat['avg']:>7.3f}s {stat['p95']:>7.3f}s {stat['max']:>7.3f}s "
            f"{stat['errors']:>6}"
        )

    all_calls = []
    for stat in endpoint_stats:
        for call in stat["calls"]:
            call["endpoint"] = stat["endpoint"]
            all_calls.append(call)
    all_calls.sort(key=lambda x: x["latency"], reverse=True)

    parts.append(f"\n🐌 Slowest individual calls:")
    for call in all_calls[:10]:
        parts.append(
            f"  {call['latency']:.3f}s — {call['endpoint']} "
            f"[{call['status']}] {call['timestamp']}"
        )

    return "\n".join(parts)
