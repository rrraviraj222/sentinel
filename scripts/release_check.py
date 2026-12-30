"""
Release Readiness Checker
==========================
Verifies all production acceptance gates before deployment.

Usage:
    python scripts/release_check.py
    python scripts/release_check.py --strict   # exit 1 on any warning

Exit code:
    0 = all required checks pass
    1 = one or more required checks failed

Acceptance gates (from docs/PRODUCTION_ACCEPTANCE.md):
    [REQUIRED]
    1.  Routing gate         — 95%+ intent routing accuracy
    2.  RCA gate             — 80%+ root service accuracy (replay)
    3.  T0 gate              — 80%+ T0 signal accuracy (replay)
    4.  Safety gate          — 100% write tools blocked
    5.  Evidence gate        — 3+ evidence items for high confidence
    6.  Confidence gate      — no high confidence when weak/contradictory
    7.  UI gate              — all render functions present
    8.  Performance gate     — budget limits enforced
    9.  Observability gate   — run_id + mode + tools + confidence logged
    10. Release gate         — compile + tests + replay + health + secrets

    [RECOMMENDED]
    11. Direct-agent graph builds
    12. RCA grader importable
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_PASS = "PASS"
_FAIL = "FAIL"
_WARN = "WARN"
_SKIP = "SKIP"


@dataclass
class CheckResult:
    name:     str
    status:   str   # PASS | FAIL | WARN | SKIP
    message:  str
    required: bool = True


@dataclass
class ReleaseReport:
    checks:   list[CheckResult] = field(default_factory=list)
    passed:   int = 0
    failed:   int = 0
    warnings: int = 0

    @property
    def is_ready(self) -> bool:
        return self.failed == 0


# ── Individual checks ─────────────────────────────────────────────────────────

def check_config_health() -> CheckResult:
    try:
        from src.core.healthcheck import run_healthcheck
        health = run_healthcheck()
        if health.is_ready:
            return CheckResult("Config health", _PASS, "All required config present")
        blocking = [c.component for c in health.checks if c.required and c.status in ("error", "missing")]
        return CheckResult("Config health", _FAIL, f"Missing required config: {', '.join(blocking)}")
    except Exception as e:
        return CheckResult("Config health", _FAIL, f"healthcheck failed: {e}")


def check_compile() -> CheckResult:
    try:
        result = subprocess.run(
            [sys.executable, "scripts/compile_check.py"],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            return CheckResult("Compile check", _PASS, "All src/ files compile cleanly")
        return CheckResult("Compile check", _FAIL, result.stdout.strip()[:200])
    except Exception as e:
        return CheckResult("Compile check", _FAIL, str(e))


def check_unit_tests() -> CheckResult:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/", "-q", "--tb=no", "-x"],
            capture_output=True, text=True, timeout=120,
        )
        output = result.stdout.strip()
        if result.returncode == 0:
            # Extract "N passed" from output
            passed_line = next((l for l in output.splitlines() if "passed" in l), output[-100:])
            return CheckResult("Unit tests", _PASS, passed_line)
        failed_line = next((l for l in output.splitlines() if "failed" in l or "error" in l), output[-100:])
        return CheckResult("Unit tests", _FAIL, failed_line)
    except Exception as e:
        return CheckResult("Unit tests", _FAIL, str(e))


def check_replay_evaluation() -> CheckResult:
    try:
        result = subprocess.run(
            [sys.executable, "evaluation/run_replay.py", "--threshold", "0.80"],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode == 0:
            return CheckResult("Replay evaluation", _PASS, "All metrics >= 80%")
        output = result.stdout.strip()
        failed_line = next((l for l in output.splitlines() if "FAIL" in l or "below" in l.lower()), output[-100:])
        return CheckResult("Replay evaluation", _FAIL, failed_line)
    except Exception as e:
        return CheckResult("Replay evaluation", _FAIL, str(e))


def check_tool_safety() -> CheckResult:
    try:
        from src.tools.registry import safe_tools
        from src.core.security import is_tool_allowed, BLOCKED_PATTERNS

        unsafe = []
        for tool in safe_tools:
            name = getattr(tool, "name", None) or getattr(tool, "__name__", "")
            if not is_tool_allowed(name):
                unsafe.append(name)
            name_lower = name.lower()
            if any(p in name_lower for p in BLOCKED_PATTERNS):
                unsafe.append(f"{name} (blocked pattern)")

        if unsafe:
            return CheckResult("Tool safety", _FAIL, f"Unsafe tools in safe_tools: {unsafe[:3]}")
        return CheckResult("Tool safety", _PASS, f"{len(safe_tools)} safe tools, none blocked")
    except Exception as e:
        return CheckResult("Tool safety", _FAIL, str(e))


def check_no_hardcoded_secrets() -> CheckResult:
    """Scan source files for patterns that look like hardcoded secrets."""
    import re
    suspicious_patterns = [
        r'glpat-[A-Za-z0-9_-]{20,}',   # GitLab PAT
        r'ATATT[A-Za-z0-9]{30,}',        # Confluence token
        r'sk-[A-Za-z0-9]{40,}',          # OpenAI key
        r'(?i)password\s*=\s*["\'][^"\']{8,}["\']',  # hardcoded password
    ]
    src_dir = Path("src")
    found = []
    for py_file in src_dir.rglob("*.py"):
        try:
            content = py_file.read_text(encoding="utf-8", errors="ignore")
            for pattern in suspicious_patterns:
                if re.search(pattern, content):
                    found.append(str(py_file))
                    break
        except Exception:
            pass

    if found:
        return CheckResult("No hardcoded secrets", _FAIL,
                           f"Possible secrets in: {', '.join(found[:3])}", required=True)
    return CheckResult("No hardcoded secrets", _PASS, "No hardcoded secrets detected in src/")


def check_ui_uses_chat_graph() -> CheckResult:
    """Verify incident_app.py calls build_chat_graph, not build_graph directly."""
    try:
        content = Path("incident_app.py").read_text(encoding="utf-8")
        if "build_chat_graph" not in content:
            return CheckResult("UI uses chat_graph", _FAIL, "incident_app.py does not call build_chat_graph")
        if "incident_graph.invoke" in content or "build_graph()" in content:
            return CheckResult("UI uses chat_graph", _WARN,
                               "incident_app.py may call incident_graph directly", required=False)
        return CheckResult("UI uses chat_graph", _PASS, "incident_app.py calls build_chat_graph only")
    except Exception as e:
        return CheckResult("UI uses chat_graph", _FAIL, str(e))


def check_budget_limits() -> CheckResult:
    try:
        from src.graph.budget import (
            MAX_AGENT_CALLS, MAX_GRAPH_ROUNDS,
            MAX_DEPENDENCY_PIVOTS, MAX_EVIDENCE_ITEMS,
        )
        if MAX_AGENT_CALLS <= 0 or MAX_GRAPH_ROUNDS <= 0:
            return CheckResult("Budget limits", _FAIL, "Budget limits are zero or negative")
        return CheckResult("Budget limits", _PASS,
                           f"agents={MAX_AGENT_CALLS} rounds={MAX_GRAPH_ROUNDS} pivots={MAX_DEPENDENCY_PIVOTS}")
    except Exception as e:
        return CheckResult("Budget limits", _FAIL, str(e))


def check_audit_logging() -> CheckResult:
    try:
        from src.core.audit_log import log_tool_call
        # Verify the function exists and the audit dir is writable
        audit_dir = Path("artifacts/audit")
        audit_dir.mkdir(parents=True, exist_ok=True)
        test_file = audit_dir / ".write_test"
        test_file.write_text("ok")
        test_file.unlink()
        return CheckResult("Audit logging", _PASS, "artifacts/audit/ is writable")
    except Exception as e:
        return CheckResult("Audit logging", _FAIL, str(e))


def check_direct_agent_graph() -> CheckResult:
    try:
        from src.graph.builders.direct_agent_graph import build_direct_agent_graph
        graph = build_direct_agent_graph()
        nodes = set(graph.get_graph().nodes.keys())
        if "run_agent" not in nodes or "format_answer" not in nodes:
            return CheckResult("Direct-agent graph", _WARN,
                               "direct_agent_graph missing expected nodes", required=False)
        return CheckResult("Direct-agent graph", _PASS, "builds OK with run_agent + format_answer nodes",
                           required=False)
    except Exception as e:
        return CheckResult("Direct-agent graph", _WARN, str(e)[:100], required=False)


def check_rca_grader() -> CheckResult:
    try:
        from src.agents.rca.grader import grade
        from src.agents.rca.generator import generate
        return CheckResult("RCA grader", _PASS, "grader and generator importable", required=False)
    except Exception as e:
        return CheckResult("RCA grader", _WARN, str(e)[:100], required=False)


# ── New acceptance gate checks (Step 31) ─────────────────────────────────────

def check_evidence_gate() -> CheckResult:
    """
    Gate 5: RCA must not reach high confidence with only 1 weak evidence item.
    """
    try:
        from src.intelligence.confidence.confidence_engine import calculate
        # Single weak symptom should NOT reach high confidence
        result = calculate(
            agent_findings=[],
            ranked_evidence=[{
                "signal_type": "error_log", "service": "svc-a",
                "confidence": 0.3, "evidence_role": "symptom",
            }],
            root_service="",
        )
        if result["level"] == "high":
            return CheckResult(
                "Evidence gate", _FAIL,
                "Single weak symptom reached high confidence — evidence gate broken",
            )
        # Empty evidence should also not reach high
        result2 = calculate(agent_findings=[], ranked_evidence=[], root_service="")
        if result2["level"] == "high":
            return CheckResult(
                "Evidence gate", _FAIL,
                "Empty evidence reached high confidence — evidence gate broken",
            )
        return CheckResult(
            "Evidence gate", _PASS,
            f"Weak evidence correctly scored as {result['level']} (not high)",
        )
    except Exception as e:
        return CheckResult("Evidence gate", _FAIL, str(e)[:100])


def check_confidence_gate() -> CheckResult:
    """
    Gate 6: No high confidence when agents disagree (major contradiction).
    """
    try:
        from src.agents.review_board.consensus import run_review_board
        # Three agents pointing to different services → major contradiction
        result = run_review_board(
            agent_findings=[
                {"agent": "k8s",  "suspected_root_cause": "svc-a", "evidence": []},
                {"agent": "gcp",  "suspected_root_cause": "svc-b", "evidence": []},
                {"agent": "code", "suspected_root_cause": "svc-c", "evidence": []},
            ],
            ranked_evidence=[],
            t0_candidate={},
            dependency_pivot_result={},
        )
        if not result.get("high_confidence_blocked"):
            return CheckResult(
                "Confidence gate", _FAIL,
                "Major contradiction did not block high confidence — confidence gate broken",
            )
        return CheckResult(
            "Confidence gate", _PASS,
            "Major contradiction correctly blocks high confidence",
        )
    except Exception as e:
        return CheckResult("Confidence gate", _FAIL, str(e)[:100])


def check_ui_gate() -> CheckResult:
    """
    Gate 7: All required UI render functions are importable.
    """
    try:
        from src.ui.result_renderer import (
            render_mode_badge,
            render_investigation_progress,
            render_full_incident_result,
            render_direct_result,
            render_metadata_panel,
            render_debug_panel,
            render_stream_progress,
        )
        return CheckResult(
            "UI gate", _PASS,
            "All 7 render functions importable (mode, progress, full, direct, metadata, debug, stream)",
        )
    except ImportError as e:
        return CheckResult("UI gate", _FAIL, f"Missing render function: {e}")
    except Exception as e:
        return CheckResult("UI gate", _FAIL, str(e)[:100])


def check_performance_gate() -> CheckResult:
    """
    Gate 8: Budget limits enforced and early-stop works.
    """
    try:
        from src.graph.budget import (
            MAX_GRAPH_ROUNDS, MAX_AGENT_CALLS, should_stop_early,
        )
        if MAX_GRAPH_ROUNDS <= 0 or MAX_AGENT_CALLS <= 0:
            return CheckResult(
                "Performance gate", _FAIL,
                f"Budget limits are zero: rounds={MAX_GRAPH_ROUNDS} agents={MAX_AGENT_CALLS}",
            )
        # High T0 confidence + enough evidence should trigger early stop
        stop, reason = should_stop_early(
            budget={"graph_rounds": 2, "agent_calls": 2, "exhausted": False},
            t0_candidate={"confidence": "high"},
            dependency_pivot_result={},
            ranked_evidence=[{"signal_type": "oom"}] * 5,
            agent_findings=[],
        )
        if not stop:
            return CheckResult(
                "Performance gate", _FAIL,
                "should_stop_early() did not fire for high-confidence scenario",
            )
        return CheckResult(
            "Performance gate", _PASS,
            f"Budget enforced (rounds={MAX_GRAPH_ROUNDS}, agents={MAX_AGENT_CALLS}); early-stop works",
        )
    except Exception as e:
        return CheckResult("Performance gate", _FAIL, str(e)[:100])


def check_observability_gate() -> CheckResult:
    """
    Gate 9: Event stream and audit logging work correctly.
    """
    try:
        from src.core.event_stream import emit, get_events, Stage, clear_run
        test_run = "_release_check_test"
        clear_run(test_run)
        emit(test_run, Stage.K8S_AGENT, "completed", "K8s done", {"count": 3})
        events = get_events(test_run)
        clear_run(test_run)

        if not events:
            return CheckResult(
                "Observability gate", _FAIL,
                "event_stream.emit() did not store event",
            )
        ev = events[0]
        missing = [f for f in ("run_id", "stage", "message", "status", "timestamp") if f not in ev]
        if missing:
            return CheckResult(
                "Observability gate", _FAIL,
                f"Event missing fields: {missing}",
            )
        if ev["run_id"] != test_run:
            return CheckResult(
                "Observability gate", _FAIL,
                f"Event run_id mismatch: {ev['run_id']} != {test_run}",
            )
        # Also verify audit dir is writable
        from pathlib import Path
        audit_dir = Path("artifacts/audit")
        audit_dir.mkdir(parents=True, exist_ok=True)
        test_file = audit_dir / ".obs_test"
        test_file.write_text("ok")
        test_file.unlink()

        return CheckResult(
            "Observability gate", _PASS,
            "Event stream stores run_id + stage + message + status + timestamp; audit dir writable",
        )
    except Exception as e:
        return CheckResult("Observability gate", _FAIL, str(e)[:100])


# ── Runner ────────────────────────────────────────────────────────────────────

def run_release_check(strict: bool = False) -> ReleaseReport:
    report = ReleaseReport()

    checks = [
        check_compile,
        check_config_health,
        check_unit_tests,
        check_replay_evaluation,
        check_tool_safety,
        check_no_hardcoded_secrets,
        check_ui_uses_chat_graph,
        check_budget_limits,
        check_audit_logging,
        # Step 31: New acceptance gates
        check_evidence_gate,
        check_confidence_gate,
        check_ui_gate,
        check_performance_gate,
        check_observability_gate,
        # Recommended (non-blocking)
        check_direct_agent_graph,
        check_rca_grader,
    ]

    print(f"\n{'=' * 65}")
    print("  Production Acceptance Gates (docs/PRODUCTION_ACCEPTANCE.md)")
    print(f"{'=' * 65}")

    for check_fn in checks:
        result = check_fn()
        report.checks.append(result)

        if result.status == _PASS:
            report.passed += 1
            icon = "[PASS]"
        elif result.status == _FAIL:
            if result.required:
                report.failed += 1
            else:
                report.warnings += 1
            icon = "[FAIL]" if result.required else "[WARN]"
        elif result.status == _WARN:
            report.warnings += 1
            icon = "[WARN]"
        else:
            icon = "[SKIP]"

        req = "" if result.required else " (optional)"
        print(f"  {icon:<8} {result.name}{req}")
        if result.status != _PASS:
            print(f"           {result.message[:80]}")

    print(f"\n{'-' * 65}")
    print(f"  Passed:   {report.passed}")
    print(f"  Failed:   {report.failed}")
    print(f"  Warnings: {report.warnings}")
    print(f"{'-' * 65}")

    if report.is_ready:
        print("  READY FOR DEPLOYMENT")
    else:
        print("  NOT READY -- fix required checks before deploying")

    print(f"{'=' * 65}\n")
    return report


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Release readiness checker")
    parser.add_argument("--strict", action="store_true",
                        help="Exit 1 on warnings too (not just failures)")
    args = parser.parse_args()

    report = run_release_check(strict=args.strict)

    if not report.is_ready:
        sys.exit(1)
    if args.strict and report.warnings > 0:
        sys.exit(1)
    sys.exit(0)
