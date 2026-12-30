"""
Investigation Event Stream
===========================
Thread-safe event stream for live investigation progress updates.

Events are emitted by graph nodes and consumed by the Streamlit UI
to show a real-time progress timeline.

Event schema:
{
    "run_id":    str,
    "stage":     str,   # node name / logical stage
    "message":   str,   # safe human-readable summary (no raw logs)
    "status":    str,   # "started" | "completed" | "failed" | "skipped"
    "timestamp": str,   # ISO-8601 UTC
    "metadata":  dict,  # optional structured data (evidence_count, confidence, etc.)
}

Rules:
  - Never stream raw logs, credentials, or sensitive payloads.
  - message is always a safe human-readable summary (<= 200 chars).
  - metadata contains only structured scalar values.
  - Thread-safe: multiple graph nodes may emit concurrently.
  - Streamlit-compatible: get_events() returns a snapshot list.

Usage (from a graph node):
    from src.core.event_stream import emit, Stage
    emit(run_id, Stage.K8S_AGENT, "started", "Running K8s agent for catalog-api")
    ...
    emit(run_id, Stage.K8S_AGENT, "completed", "K8s: 3 evidence items found",
         metadata={"evidence_count": 3, "confidence": "high"})

Usage (from Streamlit UI):
    from src.core.event_stream import get_events, get_stream
    events = get_events(run_id)   # snapshot
    for event in get_stream(run_id):  # generator (polling)
        render_event(event)
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from dataclasses import dataclass, field, asdict
from typing import Iterator


# ── Stage constants ───────────────────────────────────────────────────────────

class Stage:
    """Canonical stage names for investigation events."""
    QUERY_PARSE        = "query_parse"
    MODE_SELECTED      = "mode_selected"
    SERVICE_RESOLVED   = "service_resolved"
    PLAN_BUILT         = "plan_built"
    EVIDENCE_COLLECTION = "evidence_collection"
    SIMILAR_INCIDENTS  = "similar_incidents"
    K8S_AGENT          = "k8s_agent"
    GCP_AGENT          = "gcp_agent"
    CODE_AGENT         = "code_agent"
    KNOWLEDGE_AGENT    = "knowledge_agent"
    EVIDENCE_RANKED    = "evidence_ranked"
    T0_DETECTED        = "t0_detected"
    TRACE_COMPARED     = "trace_compared"
    DEPENDENCY_PIVOT   = "dependency_pivot"
    REVIEW_BOARD       = "review_board"
    REPLAN             = "replan"
    RCA_GENERATED      = "rca_generated"
    RCA_GRADED         = "rca_graded"
    RUNBOOK_BUILT      = "runbook_built"
    DONE               = "done"
    ERROR              = "error"


# Stage display config: (label, emoji)
STAGE_DISPLAY: dict[str, tuple[str, str]] = {
    Stage.QUERY_PARSE:       ("Understanding query",         "🔍"),
    Stage.MODE_SELECTED:     ("Mode selected",               "🎯"),
    Stage.SERVICE_RESOLVED:  ("Resolving service",           "🔗"),
    Stage.PLAN_BUILT:        ("Building investigation plan", "📋"),
    Stage.SIMILAR_INCIDENTS: ("Searching past incidents",    "🗂️"),
    Stage.K8S_AGENT:         ("Running K8s agent",           "☸️"),
    Stage.GCP_AGENT:         ("Running GCP agent",           "☁️"),
    Stage.CODE_AGENT:        ("Running Code agent",          "💻"),
    Stage.KNOWLEDGE_AGENT:   ("Running Knowledge agent",     "🧠"),
    Stage.EVIDENCE_RANKED:   ("Ranking evidence",            "📊"),
    Stage.T0_DETECTED:       ("Detecting T0",                "⏱️"),
    Stage.TRACE_COMPARED:    ("Comparing traces",            "🔀"),
    Stage.DEPENDENCY_PIVOT:  ("Checking dependency chain",   "🔄"),
    Stage.REVIEW_BOARD:      ("Review board consensus",      "⚖️"),
    Stage.REPLAN:            ("Re-evaluating plan",          "🔁"),
    Stage.RCA_GENERATED:     ("Generating RCA",              "📝"),
    Stage.RCA_GRADED:        ("Grading RCA quality",         "✅"),
    Stage.RUNBOOK_BUILT:     ("Building runbook",            "📖"),
    Stage.DONE:              ("Done",                        "🎉"),
    Stage.ERROR:             ("Error",                       "❌"),
}

# Ordered stages for the progress timeline
FULL_INCIDENT_STAGES = [
    Stage.QUERY_PARSE,
    Stage.MODE_SELECTED,
    Stage.SERVICE_RESOLVED,
    Stage.PLAN_BUILT,
    Stage.SIMILAR_INCIDENTS,
    Stage.K8S_AGENT,
    Stage.GCP_AGENT,
    Stage.CODE_AGENT,
    Stage.KNOWLEDGE_AGENT,
    Stage.EVIDENCE_RANKED,
    Stage.T0_DETECTED,
    Stage.TRACE_COMPARED,
    Stage.DEPENDENCY_PIVOT,
    Stage.REVIEW_BOARD,
    Stage.RCA_GENERATED,
    Stage.RCA_GRADED,
    Stage.DONE,
]

DIRECT_STAGES = [
    Stage.QUERY_PARSE,
    Stage.MODE_SELECTED,
    Stage.SERVICE_RESOLVED,
    Stage.RCA_GENERATED,
    Stage.DONE,
]


# ── Event schema ──────────────────────────────────────────────────────────────

@dataclass
class InvestigationEvent:
    run_id:    str
    stage:     str
    message:   str
    status:    str              # "started" | "completed" | "failed" | "skipped"
    timestamp: str              = ""
    metadata:  dict             = field(default_factory=dict)

    def __post_init__(self):
        if not self.timestamp:
            self.timestamp = datetime.now(timezone.utc).isoformat()
        # Truncate message to safe length
        if len(self.message) > 200:
            self.message = self.message[:197] + "..."

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "InvestigationEvent":
        return cls(
            run_id=d.get("run_id", ""),
            stage=d.get("stage", ""),
            message=d.get("message", ""),
            status=d.get("status", ""),
            timestamp=d.get("timestamp", ""),
            metadata=d.get("metadata") or {},
        )


# ── Thread-safe stream store ──────────────────────────────────────────────────

class _EventStore:
    """
    Thread-safe in-memory store for investigation events.
    Keyed by run_id. Each run has an ordered list of events.
    """

    def __init__(self) -> None:
        self._lock   = threading.Lock()
        self._store: dict[str, list[InvestigationEvent]] = {}

    def emit(self, event: InvestigationEvent) -> None:
        with self._lock:
            if event.run_id not in self._store:
                self._store[event.run_id] = []
            self._store[event.run_id].append(event)

    def get_events(self, run_id: str) -> list[dict]:
        with self._lock:
            return [e.to_dict() for e in self._store.get(run_id, [])]

    def get_latest_status(self, run_id: str) -> dict[str, str]:
        """Return stage -> latest status map for a run."""
        with self._lock:
            result: dict[str, str] = {}
            for ev in self._store.get(run_id, []):
                result[ev.stage] = ev.status
            return result

    def clear(self, run_id: str) -> None:
        with self._lock:
            self._store.pop(run_id, None)

    def clear_all(self) -> None:
        with self._lock:
            self._store.clear()


# Module-level store
_store = _EventStore()


# ── Public API ────────────────────────────────────────────────────────────────

def emit(
    run_id: str,
    stage: str,
    status: str,
    message: str,
    metadata: dict | None = None,
) -> None:
    """
    Emit an investigation event.

    Args:
        run_id:   unique run identifier (from state["run_id"])
        stage:    Stage constant (e.g. Stage.K8S_AGENT)
        status:   "started" | "completed" | "failed" | "skipped"
        message:  safe human-readable summary (no raw logs)
        metadata: optional structured data (evidence_count, confidence, etc.)
    """
    event = InvestigationEvent(
        run_id=run_id,
        stage=stage,
        message=message,
        status=status,
        metadata=_safe_metadata(metadata or {}),
    )
    _store.emit(event)


def get_events(run_id: str) -> list[dict]:
    """Return all events for a run as a list of dicts."""
    return _store.get_events(run_id)


def get_latest_status(run_id: str) -> dict[str, str]:
    """Return stage -> latest status map for a run."""
    return _store.get_latest_status(run_id)


def clear_run(run_id: str) -> None:
    """Clear all events for a run (call before starting a new run)."""
    _store.clear(run_id)


def clear_all() -> None:
    """Clear all events for all runs."""
    _store.clear_all()


def get_stream(
    run_id: str,
    poll_interval_s: float = 0.1,
    timeout_s: float = 300.0,
) -> Iterator[dict]:
    """
    Generator that yields new events as they arrive.

    Designed for Streamlit's st.write_stream() or manual polling.
    Stops when a DONE or ERROR event is received, or timeout is reached.

    Usage:
        for event in get_stream(run_id):
            render_event(event)
    """
    import time
    seen = 0
    elapsed = 0.0

    while elapsed < timeout_s:
        events = _store.get_events(run_id)
        for ev in events[seen:]:
            seen += 1
            yield ev
            if ev.get("status") in ("done",) or ev.get("stage") in (Stage.DONE, Stage.ERROR):
                return
        time.sleep(poll_interval_s)
        elapsed += poll_interval_s


def build_progress_summary(run_id: str, mode: str = "FULL_INCIDENT") -> list[dict]:
    """
    Build a progress summary for the UI.

    Returns a list of stage dicts with display info:
    {
        "stage":   str,
        "label":   str,
        "emoji":   str,
        "status":  str,   # "started" | "completed" | "failed" | "skipped" | "pending"
        "message": str,
        "metadata": dict,
    }
    """
    stage_order = FULL_INCIDENT_STAGES if "INCIDENT" in mode.upper() else DIRECT_STAGES
    latest = get_latest_status(run_id)
    events_by_stage = _events_by_stage(run_id)

    result = []
    for stage in stage_order:
        label, emoji = STAGE_DISPLAY.get(stage, (stage, "•"))
        status = latest.get(stage, "pending")
        last_event = events_by_stage.get(stage)
        message = last_event.get("message", "") if last_event else ""
        metadata = last_event.get("metadata", {}) if last_event else {}
        result.append({
            "stage":    stage,
            "label":    label,
            "emoji":    emoji,
            "status":   status,
            "message":  message,
            "metadata": metadata,
        })
    return result


# ── Helpers ───────────────────────────────────────────────────────────────────

def _safe_metadata(metadata: dict) -> dict:
    """
    Strip unsafe values from metadata.
    Only keep scalar values (str, int, float, bool).
    Truncate strings to 200 chars.
    """
    safe: dict = {}
    for k, v in metadata.items():
        if isinstance(v, bool):
            safe[k] = v
        elif isinstance(v, (int, float)):
            safe[k] = v
        elif isinstance(v, str):
            safe[k] = v[:200]
        # Skip lists, dicts, None
    return safe


def _events_by_stage(run_id: str) -> dict[str, dict]:
    """Return the last event for each stage."""
    result: dict[str, dict] = {}
    for ev in _store.get_events(run_id):
        result[ev["stage"]] = ev
    return result
