"""
Routing Observability Metrics
===============================
Records every routing decision for analysis.
Persists to JSONL. Never fails the graph.
"""

import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from src.common.logger import get_logger

logger = get_logger()

METRICS_PATH = Path("artifacts/observability/routing_metrics.jsonl")


def record_routing_metric(record: dict) -> None:
    """Append a routing metric record to JSONL. Never raises."""
    try:
        record.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        METRICS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(METRICS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
        logger.info(f"[ROUTING METRIC] route={record.get('route_selected')} domain={record.get('target_domain')} latency={record.get('latency_ms')}ms")
        from src.core.log_shipper import rotate_and_ship
        rotate_and_ship(METRICS_PATH)
    except Exception as e:
        logger.warning(f"[ROUTING METRIC] Write failed: {e}")


def load_routing_metrics(limit: int = 100) -> list[dict]:
    """Load recent routing metrics from JSONL."""
    if not METRICS_PATH.exists():
        return []
    lines = METRICS_PATH.read_text(encoding="utf-8").strip().splitlines()
    records = []
    for line in lines[-limit:]:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def summarize_routing_metrics() -> dict:
    """Generate summary statistics from all recorded metrics."""
    records = load_routing_metrics(limit=10000)
    if not records:
        return {"total": 0, "message": "No metrics recorded yet"}

    routes = Counter(r.get("route_selected", "unknown") for r in records)
    domains = Counter(r.get("target_domain", "none") for r in records if r.get("target_domain"))
    latencies = [r["latency_ms"] for r in records if r.get("latency_ms") is not None]
    fallbacks = sum(1 for r in records if r.get("fallback_used"))
    escalations = sum(1 for r in records if r.get("escalated_to_investigate"))

    return {
        "total": len(records),
        "route_distribution": dict(routes.most_common()),
        "domain_distribution": dict(domains.most_common()),
        "avg_latency_ms": round(sum(latencies) / len(latencies)) if latencies else 0,
        "min_latency_ms": min(latencies) if latencies else 0,
        "max_latency_ms": max(latencies) if latencies else 0,
        "fallback_count": fallbacks,
        "escalation_count": escalations,
        "last_10": records[-10:],
    }
