"""
Incident Memory Schema
=======================
Canonical schema for a stored incident record.

This is richer than the legacy IncidentSummary in
src/intelligence/service_intelligence/incident_memory.py.
It stores everything needed for similarity matching and
planner context.

Storage: artifacts/incident_memory/incidents.jsonl
One JSON object per line.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


@dataclass
class IncidentMemory:
    """
    Full incident record stored after every RCA.

    Fields match the TODO spec schema plus extras needed for
    similarity matching.
    """
    incident_id:      str
    service:          str              = ""
    root_service:     str              = ""
    root_cause:       str              = ""   # human-readable root cause description
    signals:          list[str]        = field(default_factory=list)   # signal_type values
    t0_signal:        str              = ""   # oom | deployment | latency | error_log | ...
    causal_chain:     list[str]        = field(default_factory=list)   # ordered service names
    fix_applied:      str              = ""   # short description of the fix
    confidence:       str              = ""   # low | medium | high
    created_at:       str              = ""   # ISO timestamp

    # Extra fields for similarity matching
    failure_pattern:  str              = ""   # oom_memory_leak | deployment_rollback | ...
    error_keywords:   list[str]        = field(default_factory=list)   # key error strings
    deployment_hash:  str              = ""   # MR/commit hash if deployment-related
    namespace:        str              = ""
    severity:         str              = ""   # P1 | P2 | P3
    duration_minutes: int              = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "IncidentMemory":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})

    @classmethod
    def from_rca_state(
        cls,
        incident_id: str,
        state: dict,
    ) -> "IncidentMemory":
        """
        Build an IncidentMemory from a completed investigation state dict.
        Tolerates missing fields — never raises.
        """
        parsed      = state.get("parsed_input") or {}
        t0          = state.get("t0_candidate") or {}
        pivot       = state.get("dependency_pivot_result") or {}
        final_rca   = state.get("final_rca") or {}
        ranked_ev   = state.get("ranked_evidence") or []
        causal_raw  = pivot.get("causal_chain") or []

        service      = (state.get("canonical_service_name")
                        or parsed.get("service_name") or "")
        root_service = (pivot.get("root_service")
                        or t0.get("t0_service") or service)

        rca_report  = state.get("rca_report") or {}
        root_cause_text = (
            final_rca.get("why_it_happened")
            or rca_report.get("probable_root_cause")
            or rca_report.get("summary")
            or ""
        )

        signals = list({
            (ev.get("signal_type") or ev.get("signal") or "").lower()
            for ev in ranked_ev
            if ev.get("signal_type") or ev.get("signal")
        } - {""})

        # Also extract signals from evidence_items (backup collect_findings format)
        evidence_items = state.get("evidence_items") or []
        for item in evidence_items:
            sig = (item.get("signal") or "").lower()
            if sig and sig not in signals:
                signals.append(sig)

        causal_chain = [
            c.get("service", "") for c in causal_raw if c.get("service")
        ]

        error_keywords = _extract_keywords(ranked_ev)

        return cls(
            incident_id=incident_id,
            service=service,
            root_service=root_service,
            root_cause=root_cause_text,
            signals=signals,
            t0_signal=t0.get("t0_signal") or "",
            causal_chain=causal_chain,
            fix_applied=final_rca.get("short_term_fix") or "",
            confidence=final_rca.get("confidence") or state.get("confidence") or "",
            created_at=datetime.now(timezone.utc).isoformat(),
            failure_pattern=(state.get("service_intelligence") or {}).get(
                "known_failure_patterns", [""]
            )[0] if (state.get("service_intelligence") or {}).get("known_failure_patterns") else "",
            error_keywords=error_keywords,
            namespace=(state.get("resolved_namespace")
                       or parsed.get("namespace") or ""),
            severity="",
            duration_minutes=0,
        )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _extract_keywords(ranked_ev: list[dict]) -> list[str]:
    """Extract short error keywords from evidence summaries."""
    keywords: list[str] = []
    seen: set[str] = set()
    _KEYWORD_PATTERNS = [
        "oomkilled", "exit code 137", "crashloopbackoff",
        "connection refused", "econnrefused", "timeout",
        "consumer disconnected", "memory limit", "tls", "cert",
        "deployment", "config change",
    ]
    for ev in ranked_ev[:20]:
        summary = (ev.get("summary") or ev.get("description") or "").lower()
        for kw in _KEYWORD_PATTERNS:
            if kw in summary and kw not in seen:
                seen.add(kw)
                keywords.append(kw)
    return keywords[:8]
