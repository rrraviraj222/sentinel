"""Tier 1: Regex signal extraction from CI/CD pipeline logs.

Extracts structured data points (trace IDs, status codes, URLs, error indicators).
These are universal patterns — format-agnostic, not framework-specific.

The LLM (Tier 2) interprets WHAT failed and WHY.
This module finds the DATA the LLM needs.
"""

import re
from dataclasses import dataclass, field
from typing import Optional

from src.common.logger import get_logger

logger = get_logger()

# ── Signal Patterns ──────────────────────────────────────────────────────────
# Universal patterns that work across all test frameworks and CI systems.

SIGNAL_PATTERNS = {
    # Trace ID extraction (works across all frameworks)
    "maf_request_id": re.compile(r"x-maf-req-id:\s*([a-fA-F0-9-]+)"),
    "trace_id": re.compile(r"traceId[=:]([a-fA-F0-9]+)"),
    "b3_trace": re.compile(r"x-b3-traceid:\s*([a-fA-F0-9]+)"),
    "w3c_trace": re.compile(r"traceparent:\s*\d+-([a-fA-F0-9]{32})"),

    # Status codes (universal)
    "http_status": re.compile(r"(?:HTTP|status(?:\s+code)?(?:\s+was)?)[:\s]+(\d{3})"),
    "expected_status": re.compile(r"expected[:\s]+(\d{3})"),

    # URLs (universal)
    "endpoint_url": re.compile(r"(https?://[^\s\"'<>,;]+)"),

    # Error indicators (universal)
    "connection_error": re.compile(r"ECONNREFUSED|connection refused|connect ETIMEDOUT|ECONNRESET"),
    "auth_error": re.compile(r"HTTP[/ ]401|HTTP[/ ]403|Unauthorized|Forbidden"),
    "token_expired": re.compile(r"token.*expired|JWT.*expired|token.*invalid"),
    "timeout": re.compile(r"[Tt]imed?\s*out|ETIMEDOUT|deadline exceeded|socket hang up"),

    # Build/deploy signals
    "helm_error": re.compile(r"UPGRADE FAILED|helm.*error|release .+ failed"),
    "image_pull": re.compile(r"ImagePullBackOff|ErrImagePull|image.*not found"),
    "npm_error": re.compile(r"npm ERR!"),
    "docker_error": re.compile(r"ERROR \[.+\]|failed to solve"),
    "java_compile": re.compile(r"COMPILATION ERROR|cannot find symbol"),

    # Upstream indicator
    "upstream_error_header": re.compile(r"x-upstream-error:\s*(true)", re.IGNORECASE),

    # Commit SHA (40 hex chars or short 7-8 chars in context)
    "commit_sha": re.compile(r"\b([a-f0-9]{40})\b"),
}

# Maximum log size to parse (from end of log — assertions are always at the end)
MAX_LOG_BYTES = 50 * 1024  # 50KB


@dataclass
class ExtractedSignals:
    """Structured signals extracted from a CI log via regex (Tier 1)."""
    trace_ids: list[str] = field(default_factory=list)
    endpoint_urls: list[str] = field(default_factory=list)
    actual_status_codes: list[int] = field(default_factory=list)
    expected_status_codes: list[int] = field(default_factory=list)
    commit_shas: list[str] = field(default_factory=list)
    is_upstream_error: bool = False
    has_connection_error: bool = False
    has_auth_error: bool = False
    has_token_expired: bool = False
    has_timeout: bool = False
    has_helm_error: bool = False
    has_image_pull_error: bool = False
    has_npm_error: bool = False
    has_docker_error: bool = False
    has_java_compile_error: bool = False
    raw_log_tail: str = ""  # Last portion of log for LLM (Tier 2)

    @property
    def has_any_signal(self) -> bool:
        """Whether any meaningful signals were extracted."""
        return bool(
            self.trace_ids
            or self.endpoint_urls
            or self.actual_status_codes
            or self.is_upstream_error
            or self.has_connection_error
            or self.has_auth_error
            or self.has_timeout
            or self.has_helm_error
            or self.has_image_pull_error
        )


def truncate_log(raw_log: str) -> str:
    """Take the last 50KB of a log. Assertions are always at the end."""
    if len(raw_log.encode("utf-8", errors="replace")) <= MAX_LOG_BYTES:
        return raw_log
    # Take from the end
    encoded = raw_log.encode("utf-8", errors="replace")
    truncated = encoded[-MAX_LOG_BYTES:]
    # Find first newline to avoid partial line
    first_newline = truncated.find(b"\n")
    if first_newline > 0:
        truncated = truncated[first_newline + 1:]
    return truncated.decode("utf-8", errors="replace")


def extract_signals(raw_log: str) -> ExtractedSignals:
    """Tier 1: Extract all structured signals from a CI log using regex.

    Returns an ExtractedSignals dataclass with all found data points.
    The raw_log_tail field contains the last portion for LLM interpretation (Tier 2).
    """
    log_tail = truncate_log(raw_log)
    signals = ExtractedSignals(raw_log_tail=log_tail)

    # Trace IDs (deduplicated, preserve order)
    seen_traces = set()
    for pattern_name in ("maf_request_id", "trace_id", "b3_trace", "w3c_trace"):
        for match in SIGNAL_PATTERNS[pattern_name].finditer(log_tail):
            tid = match.group(1)
            if tid not in seen_traces:
                signals.trace_ids.append(tid)
                seen_traces.add(tid)

    # Status codes
    for match in SIGNAL_PATTERNS["http_status"].finditer(log_tail):
        code = int(match.group(1))
        if 400 <= code <= 599:  # Only error codes are interesting
            signals.actual_status_codes.append(code)

    for match in SIGNAL_PATTERNS["expected_status"].finditer(log_tail):
        signals.expected_status_codes.append(int(match.group(1)))

    # Endpoint URLs (deduplicated, limit to 20)
    seen_urls = set()
    for match in SIGNAL_PATTERNS["endpoint_url"].finditer(log_tail):
        url = match.group(1).rstrip(")")  # Clean trailing parens from markdown
        if url not in seen_urls and len(seen_urls) < 20:
            signals.endpoint_urls.append(url)
            seen_urls.add(url)

    # Commit SHAs
    seen_shas = set()
    for match in SIGNAL_PATTERNS["commit_sha"].finditer(log_tail):
        sha = match.group(1)
        if sha not in seen_shas:
            signals.commit_shas.append(sha)
            seen_shas.add(sha)

    # Boolean indicators
    signals.is_upstream_error = bool(SIGNAL_PATTERNS["upstream_error_header"].search(log_tail))
    signals.has_connection_error = bool(SIGNAL_PATTERNS["connection_error"].search(log_tail))
    signals.has_auth_error = bool(SIGNAL_PATTERNS["auth_error"].search(log_tail))
    signals.has_token_expired = bool(SIGNAL_PATTERNS["token_expired"].search(log_tail))
    signals.has_timeout = bool(SIGNAL_PATTERNS["timeout"].search(log_tail))
    signals.has_helm_error = bool(SIGNAL_PATTERNS["helm_error"].search(log_tail))
    signals.has_image_pull_error = bool(SIGNAL_PATTERNS["image_pull"].search(log_tail))
    signals.has_npm_error = bool(SIGNAL_PATTERNS["npm_error"].search(log_tail))
    signals.has_docker_error = bool(SIGNAL_PATTERNS["docker_error"].search(log_tail))
    signals.has_java_compile_error = bool(SIGNAL_PATTERNS["java_compile"].search(log_tail))

    logger.info(
        f"[pipeline_log_parser] extracted: "
        f"traces={len(signals.trace_ids)} urls={len(signals.endpoint_urls)} "
        f"status_codes={signals.actual_status_codes[:5]} "
        f"upstream={signals.is_upstream_error}"
    )

    return signals
