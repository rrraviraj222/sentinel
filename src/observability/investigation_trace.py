"""
Investigation Trace Logger
============================
Generates a comprehensive human-readable trace log for each investigation.
Covers the ENTIRE pipeline from start to finish — user query to final RCA.

Output: logs/investigations/<inv_id>_trace.txt

Architecture:
  - InvestigationTrace is a singleton-per-investigation accumulator.
  - Graph nodes call trace.section(...) to add data at each step.
  - At graph END (save_incident_memory_node), trace.finalize() writes the file.
  - Thread-safe: sections can be added from parallel agents.

Usage (from any graph node):
    from src.observability.investigation_trace import get_trace
    trace = get_trace(state)
    trace.section("LOG PREFETCH", data={...})
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.common.logger import get_logger

logger = get_logger()

_TRACE_DIR = Path("logs/investigations")
_TRACE_DIR.mkdir(parents=True, exist_ok=True)

# Global registry of active traces keyed by investigation_id
_traces: dict[str, "InvestigationTrace"] = {}
_lock = threading.Lock()


def get_trace(state: dict) -> "InvestigationTrace":
    """Get or create the trace accumulator for this investigation."""
    inv_id = state.get("investigation_id") or state.get("run_id") or "unknown"
    with _lock:
        if inv_id not in _traces:
            _traces[inv_id] = InvestigationTrace(inv_id)
        return _traces[inv_id]


def cleanup_trace(inv_id: str) -> None:
    """Remove trace from registry after finalization."""
    with _lock:
        _traces.pop(inv_id, None)


class InvestigationTrace:
    """Accumulates human-readable trace sections for one investigation."""

    def __init__(self, investigation_id: str):
        self.investigation_id = investigation_id
        self.started_at = datetime.now(timezone.utc)
        self._sections: list[str] = []
        self._section_count = 0
        self._lock = threading.Lock()
        self._metadata: dict[str, Any] = {}

    def set_metadata(self, key: str, value: Any) -> None:
        """Store top-level metadata (service, namespace, etc.)."""
        with self._lock:
            self._metadata[key] = value

    def section(self, title: str, data: dict[str, Any] | None = None,
                lines: list[str] | None = None, duration_s: float | None = None) -> None:
        """Add a named section to the trace.

        Args:
            title: Section header (e.g. "LOG PREFETCH — BigQuery")
            data: Key-value pairs to render as indented lines
            lines: Pre-formatted lines to include
            duration_s: Optional timing to show in header
        """
        with self._lock:
            self._section_count += 1
            num = self._section_count

        timing = f" ({duration_s:.1f}s)" if duration_s is not None else ""
        header = (
            f"┌─────────────────────────────────────────────────────────────────────────────┐\n"
            f"│ {num}. {title}{timing:<60}│\n"
            f"├─────────────────────────────────────────────────────────────────────────────┤"
        )

        body_lines = []
        if data:
            for key, value in data.items():
                if isinstance(value, dict):
                    body_lines.append(f"│ {key}:")
                    for k, v in value.items():
                        body_lines.append(f"│   {k}: {_fmt(v)}")
                elif isinstance(value, list):
                    if not value:
                        body_lines.append(f"│ {key}: (none)")
                    elif len(value) <= 5 and all(isinstance(v, (str, int, float)) for v in value):
                        body_lines.append(f"│ {key}: {', '.join(str(v) for v in value)}")
                    else:
                        body_lines.append(f"│ {key}:")
                        for item in value[:20]:
                            if isinstance(item, dict):
                                parts = [f"{k}={_fmt(v)}" for k, v in item.items()]
                                body_lines.append(f"│   {', '.join(parts)}")
                            else:
                                body_lines.append(f"│   {_fmt(item)}")
                        if len(value) > 20:
                            body_lines.append(f"│   ... ({len(value) - 20} more)")
                else:
                    body_lines.append(f"│ {key:<22} {_fmt(value)}")

        if lines:
            for line in lines:
                body_lines.append(f"│ {line}")

        if not body_lines:
            body_lines.append("│ (no data)")

        footer = "└─────────────────────────────────────────────────────────────────────────────┘"

        section_text = "\n".join([header] + body_lines + [footer])
        with self._lock:
            self._sections.append(section_text)

    def finalize(self, state: dict) -> str | None:
        """Write the trace file and return the path. Call at end of graph."""
        try:
            total_time = (datetime.now(timezone.utc) - self.started_at).total_seconds()

            service = (
                self._metadata.get("service")
                or state.get("canonical_service_name")
                or (state.get("parsed_input") or {}).get("service_name")
                or "unknown"
            )
            namespace = (
                self._metadata.get("namespace")
                or state.get("resolved_namespace")
                or state.get("active_namespace")
                or "production"
            )

            # Build header
            header = (
                "══════════════════════════════════════════════════════════════════════════════════\n"
                "  SENTINEL INVESTIGATION TRACE\n"
                f"  ID: {self.investigation_id} | Date: {self.started_at.strftime('%Y-%m-%d %H:%M UTC')}"
                f" | Total Time: {total_time:.0f}s\n"
                f"  Service: {service} | Namespace: {namespace}\n"
                "══════════════════════════════════════════════════════════════════════════════════\n"
            )

            # Build footer
            footer = (
                "\n══════════════════════════════════════════════════════════════════════════════════\n"
                f"  END OF TRACE — {self.investigation_id}\n"
                "══════════════════════════════════════════════════════════════════════════════════\n"
            )

            content = header + "\n" + "\n\n".join(self._sections) + footer

            # Write file
            filename = f"{self.investigation_id[:8]}_trace.txt"
            filepath = _TRACE_DIR / filename
            filepath.write_text(content, encoding="utf-8")

            logger.info(f"[investigation_trace] written: {filepath} ({len(self._sections)} sections, {total_time:.0f}s)")

            # Ship to S3 if available
            try:
                from src.core.log_shipper import ship_and_index
                ship_and_index(filepath, meta={
                    "service": service,
                    "investigation_id": self.investigation_id,
                    "type": "investigation_trace",
                    "total_time_s": round(total_time, 1),
                })
            except Exception:
                pass

            # Cleanup registry
            cleanup_trace(self.investigation_id)

            return str(filepath)

        except Exception as e:
            logger.warning(f"[investigation_trace] finalize failed: {e}")
            cleanup_trace(self.investigation_id)
            return None


def _fmt(value: Any) -> str:
    """Format a value for display — truncate long strings."""
    if value is None:
        return "(none)"
    if isinstance(value, float):
        return f"{value:.3f}" if abs(value) < 100 else f"{value:.1f}"
    if isinstance(value, str) and len(value) > 120:
        return value[:117] + "..."
    return str(value)
