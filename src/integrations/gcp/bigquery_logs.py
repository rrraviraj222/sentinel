"""
BigQuery Log Fetcher
=====================
Fetches ALL log entries for a service/time window from BigQuery _AllLogs table.
Replaces the chunked Cloud Logging API approach — no rate limits, no pagination,
complete data in a single query (~7s).

Falls back gracefully if BigQuery is unavailable (missing package, auth error, etc).
"""

import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from src.common.logger import get_logger
from src.core.config import GCP_PROJECTS, BQ_DATASET, BQ_TABLE, BQ_LOGS_ENABLED, BQ_MAX_ROWS

logger = get_logger()

# Lazy-loaded BigQuery client (avoids import error if package not installed)
_bq_client = None
_bq_init_attempted = False


def _get_bq_client():
    """Get or create BigQuery client. Returns None if package not available."""
    global _bq_client, _bq_init_attempted
    if _bq_client is not None:
        return _bq_client
    if _bq_init_attempted:
        return None  # Already tried and failed — don't retry every call
    _bq_init_attempted = True
    try:
        # Inject IRSA credentials before creating BQ client (same as gcp_traces.py)
        from src.integrations.gcp.gcp_traces import _inject_irsa_creds
        _inject_irsa_creds()
    except Exception:
        pass  # Non-critical — local dev uses gcloud ADC
    try:
        from google.cloud import bigquery
        project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        if not project_id:
            logger.warning("[bq_logs] No GCP_PROJECTS configured")
            return None
        _bq_client = bigquery.Client(project=project_id)
        return _bq_client
    except ImportError as e:
        logger.warning(f"[bq_logs] google-cloud-bigquery import failed: {e}")
        return None
    except Exception as e:
        logger.warning(f"[bq_logs] Failed to create BQ client: {type(e).__name__}: {e}")
        return None


def is_available() -> bool:
    """Check if BigQuery log fetching is available and enabled."""
    if not BQ_LOGS_ENABLED:
        return False
    return _get_bq_client() is not None


def fetch_logs(
    service_name: str,
    namespace: str,
    start_time: str,
    end_time: str,
    severity_filter: str = "",
    max_rows: int = 0,
) -> Optional[list[dict]]:
    """
    Fetch all log entries from BigQuery for a service in a time window.

    Args:
        service_name: K8s service/container name (e.g. "order-service")
        namespace: K8s namespace (e.g. "production")
        start_time: ISO 8601 UTC start time
        end_time: ISO 8601 UTC end time
        severity_filter: "" = all severities, "WARNING" = WARNING+ERROR+CRITICAL
        max_rows: Safety cap on rows (0 = use BQ_MAX_ROWS from config)

    Returns:
        List of normalized log entry dicts compatible with existing pipeline.
        Returns None if BigQuery is unavailable (triggers fallback to Cloud Logging).
    """
    if not BQ_LOGS_ENABLED:
        return None

    if max_rows <= 0:
        max_rows = BQ_MAX_ROWS

    client = _get_bq_client()
    if client is None:
        return None

    project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    table_ref = f"`{project_id}.{BQ_DATASET}.{BQ_TABLE}`"

    # Check freshness — if end_time is within last 60 seconds, BQ might not have data yet
    try:
        end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00"))
        if (datetime.now(timezone.utc) - end_dt).total_seconds() < 60:
            logger.info("[bq_logs] end_time within 60s of now, skipping BQ (freshness gap)")
            return None
    except Exception:
        pass

    # Build severity clause
    severity_clause = ""
    if severity_filter:
        severity_clause = f"  AND severity >= '{severity_filter}'\n"

    # Build SQL — uses ROW_NUMBER partitioned by container_name to ensure fair
    # representation across components. Without this, high-volume components
    # (e.g. -api with gRPC traffic) consume the entire LIMIT and starve
    # low-volume components (-compute, -outbox) that carry incident signals.
    per_component_limit = max(max_rows // 4, 5000)  # Each component gets at least 5000 rows

    sql = (
        f"WITH ranked AS (\n"
        f"  SELECT\n"
        f"    timestamp,\n"
        f"    severity,\n"
        f"    COALESCE(text_payload, '') AS text_payload,\n"
        f"    json_payload,\n"
        f"    JSON_VALUE(resource.labels, '$.container_name') AS container_name,\n"
        f"    JSON_VALUE(resource.labels, '$.namespace_name') AS namespace_name,\n"
        f"    JSON_VALUE(resource.labels, '$.pod_name') AS pod_name,\n"
        f"    trace,\n"
        f"    insert_id,\n"
        f"    ROW_NUMBER() OVER (\n"
        f"      PARTITION BY JSON_VALUE(resource.labels, '$.container_name')\n"
        f"      ORDER BY timestamp ASC\n"
        f"    ) AS rn\n"
        f"  FROM {table_ref}\n"
        f"  WHERE\n"
        f"    timestamp >= TIMESTAMP('{start_time}')\n"
        f"    AND timestamp <= TIMESTAMP('{end_time}')\n"
        f"    AND (\n"
        f"      JSON_VALUE(resource.labels, '$.container_name') = '{service_name}'\n"
        f"      OR JSON_VALUE(resource.labels, '$.container_name') LIKE '{service_name}-%'\n"
        f"    )\n"
        f"    AND JSON_VALUE(resource.labels, '$.namespace_name') = '{namespace}'\n"
        f"{severity_clause}"
        f")\n"
        f"SELECT\n"
        f"  timestamp, severity, text_payload, json_payload,\n"
        f"  container_name, namespace_name, pod_name, trace, insert_id\n"
        f"FROM ranked\n"
        f"WHERE rn <= {per_component_limit}\n"
        f"ORDER BY timestamp ASC\n"
        f"LIMIT {max_rows}"
    )

    t0 = time.time()
    try:
        query_job = client.query(sql)
        rows = list(query_job.result())  # Use iterator instead of to_dataframe (no pandas dep)
        elapsed = time.time() - t0

        logger.info(
            f"[bq_logs] service={service_name} namespace={namespace} "
            f"window={start_time}->{end_time} severity={severity_filter or 'ALL'} "
            f"rows={len(rows)} time={elapsed:.2f}s"
        )

        # Convert to Cloud Logging API-compatible format (same shape existing code expects)
        entries = []
        for row in rows:
            # Extract message from text_payload or json_payload
            text_payload = row.text_payload or ""
            json_payload_raw = row.json_payload
            message = text_payload
            if not message and json_payload_raw:
                try:
                    import json
                    jp = json.loads(json_payload_raw) if isinstance(json_payload_raw, str) else json_payload_raw
                    message = jp.get("message", "") if isinstance(jp, dict) else str(jp)
                except Exception:
                    message = str(json_payload_raw)[:500]

            entry = {
                "timestamp": row.timestamp.isoformat() if hasattr(row.timestamp, 'isoformat') else str(row.timestamp),
                "severity": row.severity or "DEFAULT",
                "textPayload": message,
                "resource": {
                    "labels": {
                        "container_name": row.container_name or "",
                        "namespace_name": row.namespace_name or "",
                        "pod_name": row.pod_name or "",
                    }
                },
                "trace": row.trace or "",
                "insertId": row.insert_id or "",
            }
            # Also add jsonPayload if text_payload was empty (for compatibility)
            if not text_payload and json_payload_raw:
                try:
                    import json
                    entry["jsonPayload"] = json.loads(json_payload_raw) if isinstance(json_payload_raw, str) else json_payload_raw
                except Exception:
                    entry["jsonPayload"] = {"raw": str(json_payload_raw)[:500]}

            entries.append(entry)

        return entries

    except Exception as e:
        elapsed = time.time() - t0
        logger.warning(f"[bq_logs] query failed after {elapsed:.2f}s: {e}")
        return None  # Triggers fallback to Cloud Logging API


def fetch_trace_logs(trace_id: str, max_rows: int = 2000) -> list[dict] | None:
    """
    Fetch all log entries from BigQuery that are correlated to a specific trace_id.

    Returns logs grouped-ready with container_name, span_id, severity, and message.
    Returns None if BQ is unavailable.
    """
    if not BQ_LOGS_ENABLED:
        return None

    client = _get_bq_client()
    if client is None:
        return None

    project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
    table_ref = f"`{project_id}.{BQ_DATASET}.{BQ_TABLE}`"

    sql = (
        f"SELECT\n"
        f"  timestamp,\n"
        f"  severity,\n"
        f"  COALESCE(text_payload, '') AS text_payload,\n"
        f"  json_payload,\n"
        f"  JSON_VALUE(resource.labels, '$.container_name') AS container_name,\n"
        f"  JSON_VALUE(resource.labels, '$.namespace_name') AS namespace_name,\n"
        f"  JSON_VALUE(resource.labels, '$.pod_name') AS pod_name,\n"
        f"  trace,\n"
        f"  span_id,\n"
        f"  insert_id\n"
        f"FROM {table_ref}\n"
        f"WHERE trace LIKE '%{trace_id}%'\n"
        f"ORDER BY timestamp ASC\n"
        f"LIMIT {max_rows}"
    )

    t0 = time.time()
    try:
        query_job = client.query(sql)
        rows = list(query_job.result())
        elapsed = time.time() - t0

        logger.info(
            f"[bq_logs] trace_enrichment trace_id={trace_id} "
            f"rows={len(rows)} time={elapsed:.2f}s"
        )

        entries = []
        for row in rows:
            text_payload = row.text_payload or ""
            json_payload_raw = row.json_payload
            message = text_payload
            if not message and json_payload_raw:
                try:
                    import json
                    jp = json.loads(json_payload_raw) if isinstance(json_payload_raw, str) else json_payload_raw
                    message = jp.get("message", "") if isinstance(jp, dict) else str(jp)
                except Exception:
                    message = str(json_payload_raw)[:500]

            entries.append({
                "timestamp": row.timestamp.isoformat() if hasattr(row.timestamp, 'isoformat') else str(row.timestamp),
                "severity": row.severity or "DEFAULT",
                "message": message[:1000],
                "container_name": row.container_name or "",
                "namespace_name": row.namespace_name or "",
                "pod_name": row.pod_name or "",
                "span_id": row.span_id or "",
                "trace": row.trace or "",
                "insert_id": row.insert_id or "",
            })

        return entries

    except Exception as e:
        elapsed = time.time() - t0
        logger.warning(f"[bq_logs] trace_enrichment query failed after {elapsed:.2f}s: {e}")
        return None
