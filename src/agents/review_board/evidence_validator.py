"""
Evidence Validator
===================
Checks whether the collected evidence actually supports the claimed
root cause and signal types.

Rules:
  1. Root cause claims a signal type → at least one evidence item
     with that signal type must exist.
  2. Root cause claims a specific service → at least one evidence
     item for that service must exist.
  3. Deployment root cause → deployment evidence must exist.
  4. OOM root cause → oom or restart evidence must exist.
  5. Latency root cause → latency or trace evidence must exist.

Output:
    list[MissingEvidence]  — each item describes what is claimed but not supported.

Each MissingEvidence:
{
    "claim":       str,   # what was claimed
    "expected":    str,   # what evidence was expected
    "severity":    str,   # "critical" | "warning"
}
"""
from __future__ import annotations

from dataclasses import dataclass, asdict


@dataclass
class MissingEvidence:
    claim:    str
    expected: str
    severity: str   # "critical" | "warning"

    def to_dict(self) -> dict:
        return asdict(self)


# Signal keywords that imply specific evidence requirements
_SIGNAL_REQUIREMENTS: dict[str, list[str]] = {
    "oom":        ["oom", "restart"],
    "deployment": ["deployment", "config"],
    "latency":    ["latency", "trace"],
    "error_log":  ["error_log", "restart"],
    "restart":    ["restart", "oom"],
    "config":     ["config", "deployment"],
    "dependency": ["dependency", "trace"],
}

# Root cause keywords → required signal types
_ROOT_CAUSE_KEYWORDS: list[tuple[list[str], list[str], str]] = [
    (["oom", "memory", "killed", "exit code 137"],  ["oom", "restart"],    "critical"),
    (["deploy", "rollout", "config change"],         ["deployment", "config"], "critical"),
    (["latency", "slow", "timeout"],                 ["latency", "trace"],  "warning"),
    (["consumer", "rabbitmq", "kafka", "worker"],    ["restart", "dependency"], "warning"),
    (["cert", "tls", "ssl"],                         ["error_log"],         "warning"),
    (["connection refused", "econnrefused"],         ["error_log", "dependency"], "warning"),
]


def validate(
    root_service: str,
    root_cause: str,
    t0_signal: str,
    ranked_evidence: list[dict],
    agent_findings: list[dict],
) -> list[dict]:
    """
    Validate that evidence supports the claimed root cause.

    Returns list of MissingEvidence dicts (empty = fully supported).
    """
    missing: list[MissingEvidence] = []
    evidence_signals = _extract_signals(ranked_evidence)
    evidence_services = _extract_services(ranked_evidence)
    root_cause_lower = (root_cause or "").lower()

    # Rule 1: Root service must have at least one evidence item
    if root_service and root_service not in evidence_services:
        missing.append(MissingEvidence(
            claim=f"Root service is {root_service!r}",
            expected=f"At least one evidence item for service {root_service!r}",
            severity="critical",
        ))

    # Rule 2: T0 signal must have supporting evidence
    if t0_signal and t0_signal not in evidence_signals:
        required = _SIGNAL_REQUIREMENTS.get(t0_signal, [t0_signal])
        if not any(r in evidence_signals for r in required):
            missing.append(MissingEvidence(
                claim=f"T0 signal is {t0_signal!r}",
                expected=f"Evidence with signal type in {required}",
                severity="critical",
            ))

    # Rule 3: Root cause text implies specific evidence
    for keywords, required_signals, severity in _ROOT_CAUSE_KEYWORDS:
        if any(kw in root_cause_lower for kw in keywords):
            if not any(sig in evidence_signals for sig in required_signals):
                missing.append(MissingEvidence(
                    claim=f"Root cause mentions {keywords[0]!r}",
                    expected=f"Evidence with signal type in {required_signals}",
                    severity=severity,
                ))

    # Rule 4: No evidence at all
    if not ranked_evidence:
        missing.append(MissingEvidence(
            claim="Root cause identified",
            expected="At least one evidence item to support the claim",
            severity="critical",
        ))

    return [m.to_dict() for m in missing]


def _extract_signals(evidence: list[dict]) -> set[str]:
    return {
        (ev.get("signal_type") or ev.get("signal") or "").lower()
        for ev in evidence
        if ev.get("signal_type") or ev.get("signal")
    } - {""}


def _extract_services(evidence: list[dict]) -> set[str]:
    return {
        (ev.get("service") or "").lower()
        for ev in evidence
        if ev.get("service")
    } - {""}
