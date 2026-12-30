"""
Golden Trace
=============
Two complementary schemas:

1. GoldenTrace (Step 20) — latency/error-rate baseline for a service.
   Used by: planner, RCA generator deviation_summary().

2. FlowGoldenTrace (Step 22) — expected hop-by-hop call sequence.
   Used by: trace_comparator.compare() for structural trace comparison.

Golden traces are stored in:
  artifacts/golden_traces/<service_name>.json          (GoldenTrace)
  artifacts/golden_traces/<service_name>__flow.json    (FlowGoldenTrace)

If no golden trace exists the comparator degrades gracefully.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path


# ── FlowStep + FlowGoldenTrace (Step 22) ─────────────────────────────────────

@dataclass
class FlowStep:
    """One expected hop in the normal call sequence."""
    service:              str
    operation:            str   = ""     # e.g. "GET /api/v1/plans"
    expected_latency_ms:  float = 0.0   # 0 = no expectation
    required:             bool  = True  # if True, absence is a hard failure signal

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "FlowStep":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class FlowGoldenTrace:
    """
    Expected hop-by-hop call sequence for a named flow.

    Schema (from TODO spec):
    {
        "service":         str,          # entry-point service
        "flow_name":       str,          # e.g. "create_plan"
        "normal_sequence": [FlowStep]    # ordered expected hops
    }
    """
    service:         str
    flow_name:       str             = ""
    normal_sequence: list[FlowStep]  = field(default_factory=list)
    captured_at:     str             = ""
    notes:           str             = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["normal_sequence"] = [s.to_dict() for s in self.normal_sequence]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "FlowGoldenTrace":
        steps = [
            FlowStep.from_dict(s) for s in (d.get("normal_sequence") or [])
        ]
        return cls(
            service=d.get("service", ""),
            flow_name=d.get("flow_name", ""),
            normal_sequence=steps,
            captured_at=d.get("captured_at", ""),
            notes=d.get("notes", ""),
        )


def get_flow_golden_trace(service_name: str, flow_name: str = "") -> "FlowGoldenTrace | None":
    """
    Load a FlowGoldenTrace for a service from disk.
    Returns None if not found.
    """
    path = _flow_trace_path(service_name, flow_name)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return FlowGoldenTrace.from_dict(data)
    except Exception:
        return None


def save_flow_golden_trace(trace: FlowGoldenTrace) -> None:
    """Persist a FlowGoldenTrace to disk."""
    path = _flow_trace_path(trace.service, trace.flow_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trace.to_dict(), indent=2))


def _flow_trace_path(service_name: str, flow_name: str = "") -> Path:
    safe_svc  = service_name.replace("/", "_").replace("\\", "_")
    safe_flow = ("__" + flow_name.replace("/", "_")) if flow_name else "__flow"
    return Path("artifacts") / "golden_traces" / f"{safe_svc}{safe_flow}.json"


# ── GoldenTrace (Step 20) ─────────────────────────────────────────────────────

@dataclass
class GoldenTrace:
    service_name:       str
    captured_at:        str              = ""   # ISO timestamp
    p50_ms:             float            = 0.0
    p95_ms:             float            = 0.0
    p99_ms:             float            = 0.0
    error_rate:         float            = 0.0  # 0.0 - 1.0
    downstream_calls:   list[str]        = field(default_factory=list)
    expected_rps:       float            = 0.0
    notes:              str              = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "GoldenTrace":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def deviation_summary(self, current_p99_ms: float, current_error_rate: float) -> str:
        """
        Return a human-readable deviation summary.

        Example:
        "p99 is 3.2x above golden baseline (450ms vs 140ms).
         Error rate is 12x above baseline (0.12 vs 0.01)."
        """
        parts: list[str] = []

        if self.p99_ms > 0 and current_p99_ms > 0:
            ratio = current_p99_ms / self.p99_ms
            if ratio >= 1.5:
                parts.append(
                    f"p99 is {ratio:.1f}x above golden baseline "
                    f"({current_p99_ms:.0f}ms vs {self.p99_ms:.0f}ms)"
                )

        if self.error_rate > 0 and current_error_rate > 0:
            ratio = current_error_rate / self.error_rate
            if ratio >= 2.0:
                parts.append(
                    f"error rate is {ratio:.1f}x above baseline "
                    f"({current_error_rate:.3f} vs {self.error_rate:.3f})"
                )
        elif self.error_rate == 0 and current_error_rate > 0.01:
            parts.append(
                f"error rate elevated ({current_error_rate:.3f}) — baseline was 0"
            )

        return ". ".join(parts) + "." if parts else "Within golden baseline."


# ── Public API ────────────────────────────────────────────────────────────────

def get_golden_trace(service_name: str) -> GoldenTrace | None:
    """
    Load a golden trace for a service from disk.
    Returns None if not found.
    """
    path = _golden_trace_path(service_name)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        return GoldenTrace.from_dict(data)
    except Exception:
        return None


def save_golden_trace(trace: GoldenTrace) -> None:
    """Persist a golden trace to disk."""
    path = _golden_trace_path(trace.service_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(trace.to_dict(), indent=2))


def capture_golden_trace(
    service_name: str,
    p50_ms: float,
    p95_ms: float,
    p99_ms: float,
    error_rate: float,
    downstream_calls: list[str] | None = None,
    expected_rps: float = 0.0,
    notes: str = "",
) -> GoldenTrace:
    """
    Capture and persist a new golden trace for a service.
    Call this during a known-good period.
    """
    from datetime import datetime, timezone
    trace = GoldenTrace(
        service_name=service_name,
        captured_at=datetime.now(timezone.utc).isoformat(),
        p50_ms=p50_ms,
        p95_ms=p95_ms,
        p99_ms=p99_ms,
        error_rate=error_rate,
        downstream_calls=downstream_calls or [],
        expected_rps=expected_rps,
        notes=notes,
    )
    save_golden_trace(trace)
    return trace


# ── Helpers ───────────────────────────────────────────────────────────────────

def _golden_trace_path(service_name: str) -> Path:
    safe_name = service_name.replace("/", "_").replace("\\", "_")
    return Path("artifacts") / "golden_traces" / f"{safe_name}.json"
