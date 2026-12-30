"""
Failure Signal Adapters
========================
Optional adapters that extract FailureSignal dicts from raw telemetry.
Each adapter is independent — missing data produces empty list, never crashes.

All adapters output:
{
    "category": str,
    "role": ROOT_CAUSE|PROPAGATION|SYMPTOM|NOISE,
    "service": str,
    "timestamp": str,
    "confidence": float,
    "evidence": [str, ...]
}
"""

from __future__ import annotations
from src.common.logger import get_logger
from src.graph.intelligence.failure_intelligence import (
    RESOURCE_EXHAUSTION, PROCESS_CRASH, CONSUMER_DEATH,
    BACKPRESSURE, RETRY_STORM, DATA_VOLUME_GROWTH,
    CONFIG_REGRESSION, DEPLOYMENT_REGRESSION,
    ROOT_CAUSE, PROPAGATION, SYMPTOM,
)

logger = get_logger()


def _signal(category, role, service, timestamp, confidence, evidence):
    return {
        "category": category,
        "role": role,
        "service": service,
        "timestamp": timestamp,
        "confidence": round(confidence, 3),
        "evidence": evidence if isinstance(evidence, list) else [str(evidence)],
    }


# ── Adapter 1: Application OOM log search ────────────────────────────────────

def extract_oom_signals(gcp_logs: str | list, service: str) -> list[dict]:
    """
    Search GCP log text or list for OOM/memory-exhaustion patterns.
    Returns ROOT_CAUSE signals if found.
    """
    signals = []
    _OOM_PATTERNS = [
        "outofmemoryexception", "out of memory", "system.outofmemory",
        "heap exhaustion", "gc overhead limit", "oomkilled",
        "memory limit exceeded", "cannot allocate memory",
        "failed to allocate", "allocation failed",
    ]

    entries = _to_entries(gcp_logs)
    for entry in entries:
        text = _entry_text(entry).lower()
        matched = [p for p in _OOM_PATTERNS if p in text]
        if matched:
            ts = _entry_ts(entry)
            signals.append(_signal(
                RESOURCE_EXHAUSTION, ROOT_CAUSE, service, ts,
                confidence=0.90,
                evidence=[f"OOM pattern matched: {matched[0]}", text[:200]],
            ))
            logger.info(f"[signal_adapter] OOM detected service={service} pattern={matched[0]}")

    return signals[:3]  # cap at 3 — same OOM repeating is one root cause


# ── Adapter 2: Database table-size / retention signal ────────────────────────

def extract_db_growth_signals(
    log_text: str | list,
    service: str,
    table_hints: list[str] | None = None,
) -> list[dict]:
    """
    Detect unbounded table growth or disabled cleanup from logs/code analysis.
    """
    signals = []
    _GROWTH_PATTERNS = [
        "table size", "table too large", "excessive records",
        "cleanup disabled", "retention disabled", "cleaning mechanism disabled",
        "purge logic", "delete logic removed", "no cleanup",
        "growing records", "unbounded growth",
    ]
    hints = [h.lower() for h in (table_hints or [])]

    entries = _to_entries(log_text)
    for entry in entries:
        text = _entry_text(entry).lower()
        matched = [p for p in _GROWTH_PATTERNS if p in text]
        table_matched = [h for h in hints if h in text]
        if matched or table_matched:
            ts = _entry_ts(entry)
            evidence = []
            if matched:
                evidence.append(f"Growth pattern: {matched[0]}")
            if table_matched:
                evidence.append(f"Table hint matched: {table_matched[0]}")
            evidence.append(text[:200])
            signals.append(_signal(
                DATA_VOLUME_GROWTH, ROOT_CAUSE, service, ts,
                confidence=0.85,
                evidence=evidence,
            ))
            logger.info(f"[signal_adapter] DB growth detected service={service}")

    return signals[:2]


# ── Adapter 3: Async consumer health signal ───────────────────────────────────

def extract_consumer_health_signals(
    log_text: str | list,
    service: str,
) -> list[dict]:
    """
    Detect consumer/worker thread death or queue stall from logs.
    """
    signals = []
    _CONSUMER_DEATH_PATTERNS = [
        "consumer thread died", "consumer disconnected", "consumer closed",
        "consumer connection lost", "consumer stopped", "worker thread terminated",
        "worker stopped", "worker crashed", "thread killed",
        "channel closed", "broker disconnected", "async connection closed",
    ]
    _BACKPRESSURE_PATTERNS = [
        "messages not consumed", "queue growing", "message backlog",
        "consumer lag", "processing stalled", "no messages consumed",
        "queue depth", "messages unacked", "event backlog", "job queue full",
    ]

    entries = _to_entries(log_text)
    for entry in entries:
        text = _entry_text(entry).lower()
        death_match = next((p for p in _CONSUMER_DEATH_PATTERNS if p in text), None)
        bp_match = next((p for p in _BACKPRESSURE_PATTERNS if p in text), None)

        if death_match:
            ts = _entry_ts(entry)
            signals.append(_signal(
                CONSUMER_DEATH, PROPAGATION, service, ts,
                confidence=0.80,
                evidence=[f"Consumer death: {death_match}", text[:200]],
            ))
            logger.info(f"[signal_adapter] consumer death detected service={service}")
        elif bp_match:
            ts = _entry_ts(entry)
            signals.append(_signal(
                BACKPRESSURE, PROPAGATION, service, ts,
                confidence=0.72,
                evidence=[f"Backpressure: {bp_match}", text[:200]],
            ))

    return signals[:3]


# ── Adapter 4: Deployment / config change signal ──────────────────────────────

def extract_deployment_signals(
    mr_list: list[dict],
    service: str,
    incident_time: str = "",
) -> list[dict]:
    """
    Detect recent deployments or config changes near the incident time.
    mr_list: list of MR dicts with keys: title, merged_at, author
    """
    signals = []
    if not mr_list:
        return signals

    _RISKY_PATTERNS = [
        "disable", "remove", "delete", "cleanup", "purge",
        "config", "flag", "toggle", "migration", "schema",
        "breaking", "revert", "rollback",
    ]

    from src.core.time_window_manager import _to_utc
    incident_dt = None
    if incident_time:
        try:
            incident_dt = _to_utc(incident_time)
        except Exception:
            pass

    for mr in mr_list[:10]:
        title = str(mr.get("title", "")).lower()
        merged_at = mr.get("merged_at") or mr.get("date", "")

        # Check if MR was merged within 7 days before incident
        if incident_dt and merged_at:
            try:
                mr_dt = _to_utc(merged_at)
                delta_days = (incident_dt - mr_dt).total_seconds() / 86400
                if not (0 <= delta_days <= 7):
                    continue
            except Exception:
                pass

        risky = [p for p in _RISKY_PATTERNS if p in title]
        if risky:
            signals.append(_signal(
                DEPLOYMENT_REGRESSION, PROPAGATION, service, merged_at,
                confidence=0.65,
                evidence=[
                    f"Risky MR: {mr.get('title', '')}",
                    f"Merged: {merged_at}",
                    f"Risk patterns: {risky}",
                ],
            ))
            logger.info(f"[signal_adapter] risky deployment detected service={service} mr={mr.get('title','')[:50]}")

    return signals[:3]


# ── Adapter 5: Queue / backlog signal ─────────────────────────────────────────

def extract_queue_signals(
    queue_metrics: dict,
    service: str,
    timestamp: str = "",
) -> list[dict]:
    """
    Detect queue backlog from metrics dict.
    queue_metrics: {queue_name: {depth: int, consumers: int, unacked: int}}
    """
    signals = []
    if not queue_metrics:
        return signals

    for queue_name, metrics in queue_metrics.items():
        if not isinstance(metrics, dict):
            continue
        depth    = int(metrics.get("depth", 0) or 0)
        consumers = int(metrics.get("consumers", 1) or 1)
        unacked  = int(metrics.get("unacked", 0) or 0)

        if consumers == 0:
            signals.append(_signal(
                CONSUMER_DEATH, PROPAGATION, service, timestamp,
                confidence=0.88,
                evidence=[f"Queue {queue_name}: 0 consumers active", f"depth={depth} unacked={unacked}"],
            ))
            logger.info(f"[signal_adapter] zero consumers on queue={queue_name} service={service}")
        elif depth > 1000 or unacked > 500:
            signals.append(_signal(
                BACKPRESSURE, PROPAGATION, service, timestamp,
                confidence=0.75,
                evidence=[f"Queue {queue_name}: depth={depth} unacked={unacked}"],
            ))

    return signals[:3]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _to_entries(data) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, str):
        # Treat each line as an entry
        return [{"message": line} for line in data.splitlines() if line.strip()]
    return []


def _entry_text(entry) -> str:
    if isinstance(entry, dict):
        return " ".join([
            str(entry.get("message", "")),
            str(entry.get("textPayload", "")),
            str(entry.get("signal", "")),
            str(entry.get("description", "")),
        ])
    return str(entry)


def _entry_ts(entry) -> str:
    if isinstance(entry, dict):
        return entry.get("timestamp") or entry.get("time") or ""
    return ""


# ── Convenience: run all adapters on state ────────────────────────────────────

def extract_all_signals(state: dict) -> list[dict]:
    """
    Run all adapters against available state data.
    Returns list of FailureSignal dicts ready for classify_evidence_batch.
    """
    signals = []
    parsed = state.get("parsed_input", {}) or {}
    service = parsed.get("service_name", "unknown")
    incident_time = parsed.get("incident_time", "")

    # GCP logs
    raw_gcp = state.get("raw_gcp_evidence", {}) or {}
    log_text = raw_gcp.get("error_logs", "")
    if log_text:
        signals.extend(extract_oom_signals(log_text, service))
        signals.extend(extract_db_growth_signals(log_text, service))
        signals.extend(extract_consumer_health_signals(log_text, service))

    # Code findings — MR list
    code = state.get("code_findings", {}) or {}
    recent_mrs = code.get("recent_mrs") or []
    if isinstance(recent_mrs, list):
        signals.extend(extract_deployment_signals(recent_mrs, service, incident_time))

    # Queue metrics (if available from knowledge/monitoring)
    queue_metrics = state.get("queue_metrics") or {}
    if queue_metrics:
        signals.extend(extract_queue_signals(queue_metrics, service))

    logger.info(f"[signal_adapter] extracted {len(signals)} signals from adapters")
    return signals
