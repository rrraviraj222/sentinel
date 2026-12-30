"""
Test Failure Intelligence
==========================
Classifies Cypress/smoke test failures and correlates with backend signals.

Failure categories for test failures:
- FRONTEND_SELECTOR   — element not found, selector changed
- API_ERROR           — 4xx/5xx from backend
- BACKEND_REGRESSION  — test was passing, now failing after deploy
- TEST_DATA_ISSUE      — missing/stale test data
- AUTH_TOKEN_ISSUE     — auth/token expired or misconfigured
- FLAKY_TEST          — intermittent, no consistent failure pattern
- ENVIRONMENT_ISSUE   — infra/config problem in test environment
- UNKNOWN_TEST_FAILURE
"""

from __future__ import annotations
from src.common.logger import get_logger

logger = get_logger()

# ── Test failure categories ───────────────────────────────────────────────────

FRONTEND_SELECTOR    = "FRONTEND_SELECTOR"
API_ERROR            = "API_ERROR"
BACKEND_REGRESSION   = "BACKEND_REGRESSION"
TEST_DATA_ISSUE      = "TEST_DATA_ISSUE"
AUTH_TOKEN_ISSUE     = "AUTH_TOKEN_ISSUE"
FLAKY_TEST           = "FLAKY_TEST"
ENVIRONMENT_ISSUE    = "ENVIRONMENT_ISSUE"
UNKNOWN_TEST_FAILURE = "UNKNOWN_TEST_FAILURE"

# ── Pattern tables ────────────────────────────────────────────────────────────

def _result(category: str, confidence: float, reason: str, is_flaky: bool = False) -> dict:
    return {"category": category, "confidence": confidence, "reason": reason, "is_flaky": is_flaky}


_SELECTOR_PATTERNS = [
    "element not found", "no element found", "selector", "cy.get",
    "timed out retrying", "expected to find element", "not visible",
    "detached from dom", "element is detached",
]
_API_ERROR_PATTERNS = [
    "status 4", "status 5", "http 4", "http 5", "xhr failed",
    "api request failed", "fetch failed", "network request failed",
    "500", "503", "404", "401", "403",
]
_AUTH_PATTERNS = [
    "unauthorized", "401", "403", "token expired", "invalid token",
    "authentication failed", "login failed", "session expired",
    "access denied", "forbidden",
]
_DATA_PATTERNS = [
    "no data", "empty response", "null", "undefined", "not found",
    "missing fixture", "fixture not found", "test data",
]
_FLAKY_PATTERNS = [
    "flaky", "intermittent", "sometimes fails", "retry", "timeout",
    "timed out", "exceeded timeout", "async", "race condition",
]
_ENV_PATTERNS = [
    "connection refused", "econnrefused", "enotfound", "dns",
    "environment", "config", "baseurl", "host not found",
    "certificate", "ssl", "proxy",
]


def classify_test_failure(test_result: dict) -> dict:
    """
    Classify a single test failure.

    Input: {name, error, stack, duration_ms, retries, file, url}
    Returns: {category, confidence, reason, service_hint, is_flaky}
    """
    error = str(test_result.get("error", "")).lower()
    stack = str(test_result.get("stack", "")).lower()
    name  = str(test_result.get("name", "")).lower()
    combined = f"{error} {stack} {name}"

    retries = int(test_result.get("retries", 0) or 0)
    duration = float(test_result.get("duration_ms", 0) or 0)

    # Auth check first — most specific
    if any(p in combined for p in _AUTH_PATTERNS):
        return _result(AUTH_TOKEN_ISSUE, 0.85, "auth_pattern_matched", is_flaky=False)

    # API errors
    if any(p in combined for p in _API_ERROR_PATTERNS):
        return _result(API_ERROR, 0.80, "api_error_pattern_matched", is_flaky=False)

    # Selector issues
    if any(p in combined for p in _SELECTOR_PATTERNS):
        return _result(FRONTEND_SELECTOR, 0.78, "selector_pattern_matched", is_flaky=False)

    # Test data
    if any(p in combined for p in _DATA_PATTERNS):
        return _result(TEST_DATA_ISSUE, 0.72, "data_pattern_matched", is_flaky=False)

    # Environment
    if any(p in combined for p in _ENV_PATTERNS):
        return _result(ENVIRONMENT_ISSUE, 0.75, "env_pattern_matched", is_flaky=False)

    # Flaky — timeout + retries
    if retries > 0 or any(p in combined for p in _FLAKY_PATTERNS):
        return _result(FLAKY_TEST, 0.60, "flaky_pattern_matched", is_flaky=True)

    return _result(UNKNOWN_TEST_FAILURE, 0.30, "no_pattern_matched", is_flaky=False)


def parse_cypress_report(report: dict | str) -> list[dict]:
    """
    Parse a Cypress JSON report into a list of failed test dicts.
    Accepts raw JSON dict or JSON string.
    """
    import json
    if isinstance(report, str):
        try:
            report = json.loads(report)
        except Exception:
            return []

    failures = []
    suites = report.get("results", report.get("suites", [report] if "tests" in report else []))

    for suite in suites:
        for test in suite.get("tests", []):
            if test.get("state") in ("failed", "pending") or test.get("err"):
                failures.append({
                    "name":        test.get("fullTitle") or test.get("title", ""),
                    "file":        suite.get("file", ""),
                    "error":       str(test.get("err", {}).get("message", "") if isinstance(test.get("err"), dict) else test.get("err", "")),
                    "stack":       str(test.get("err", {}).get("stack", "") if isinstance(test.get("err"), dict) else ""),
                    "duration_ms": test.get("duration", 0),
                    "retries":     test.get("retries", 0),
                })

    return failures


def parse_pipeline_log(log_text: str) -> list[dict]:
    """
    Extract test failures from CI/CD pipeline log text.
    Looks for common test runner output patterns.
    """
    import re
    failures = []
    lines = log_text.splitlines()

    # Patterns: Jest, Cypress, pytest, dotnet test
    fail_patterns = [
        r"FAIL\s+(.+\.(?:spec|test)\.[jt]sx?)",
        r"failing:\s+(.+)",
        r"FAILED\s+(.+)",
        r"Error:\s+(.+)",
        r"AssertionError:\s+(.+)",
    ]

    for i, line in enumerate(lines):
        for pattern in fail_patterns:
            match = re.search(pattern, line, re.IGNORECASE)
            if match:
                context = " ".join(lines[max(0, i-2):i+3])
                failures.append({
                    "name": match.group(1)[:100],
                    "error": context[:300],
                    "stack": "",
                    "duration_ms": 0,
                    "retries": 0,
                })
                break

    return failures[:20]


def map_test_to_service(test_name: str, service_registry: dict) -> str:
    """
    Map a test name to a backend service using naming conventions.
    service_registry: {service_name: [keywords]}
    """
    test_lower = test_name.lower()

    for service, keywords in service_registry.items():
        if any(kw.lower() in test_lower for kw in keywords):
            return service

    # Fallback: extract service-like name from test path
    import re
    match = re.search(r"([a-z][a-z0-9-]+(?:-api|-service|-compute|-worker))", test_lower)
    if match:
        return match.group(1)

    return "unknown"


def correlate_test_failures_with_backend(
    test_failures: list[dict],
    state: dict,
) -> dict:
    """
    Correlate classified test failures with backend evidence.

    Returns:
    {
        "test_failure_summary": {...},
        "correlated_services": [...],
        "likely_cause": str,
        "signals": [FailureSignal, ...]
    }
    """
    from src.graph.intelligence.failure_intelligence import (
        classify_evidence_batch, build_failure_chain,
        DEPENDENCY_UNAVAILABLE, DEPLOYMENT_REGRESSION,
        ROOT_CAUSE, PROPAGATION, SYMPTOM,
    )

    if not test_failures:
        return {"test_failure_summary": {}, "correlated_services": [], "likely_cause": "", "signals": []}

    # Classify each test failure
    classified_tests = []
    category_counts: dict[str, int] = {}
    for tf in test_failures:
        result = classify_test_failure(tf)
        tf["test_failure_category"] = result["category"]
        tf["test_failure_confidence"] = result["confidence"]
        tf["is_flaky"] = result["is_flaky"]
        classified_tests.append(tf)
        cat = result["category"]
        category_counts[cat] = category_counts.get(cat, 0) + 1

    # Dominant failure category
    dominant = max(category_counts, key=category_counts.get) if category_counts else UNKNOWN_TEST_FAILURE
    total = len(classified_tests)
    flaky_count = sum(1 for t in classified_tests if t.get("is_flaky"))

    logger.info(f"[test_intel] classified {total} failures dominant={dominant} flaky={flaky_count}")

    # Convert to FailureSignal format for correlation with backend evidence
    signals = []
    for tf in classified_tests[:5]:
        cat = tf.get("test_failure_category", UNKNOWN_TEST_FAILURE)
        role = ROOT_CAUSE if cat in (BACKEND_REGRESSION, API_ERROR) else SYMPTOM
        signals.append({
            "service": "test-suite",
            "signal": f"Test failure: {tf.get('name', '')[:80]}",
            "description": tf.get("error", "")[:200],
            "timestamp": "",
            "failure_category": cat,
            "failure_role": role,
            "failure_score": tf.get("test_failure_confidence", 0.5),
            "failure_reason": "test_failure_classification",
            "source": "cypress",
        })

    # Check if backend evidence supports the test failure category
    ranked = state.get("ranked_evidence", []) or []
    backend_has_5xx = any(
        "5xx" in str(e.get("signal", "")).lower() or "500" in str(e.get("signal", ""))
        for e in ranked
    )
    backend_has_deploy = any(
        "deploy" in str(e.get("signal", "")).lower()
        for e in ranked
    )

    likely_cause = dominant
    if dominant == API_ERROR and backend_has_5xx:
        likely_cause = f"{API_ERROR} (confirmed by backend 5xx logs)"
    elif dominant == BACKEND_REGRESSION and backend_has_deploy:
        likely_cause = f"{BACKEND_REGRESSION} (correlated with recent deployment)"
    elif flaky_count > total * 0.6:
        likely_cause = f"{FLAKY_TEST} (>60% of failures are flaky)"

    return {
        "test_failure_summary": {
            "total": total,
            "by_category": category_counts,
            "flaky_count": flaky_count,
            "dominant_category": dominant,
        },
        "correlated_services": list({
            map_test_to_service(tf.get("name", ""), {}) for tf in classified_tests
        }),
        "likely_cause": likely_cause,
        "signals": signals,
    }
