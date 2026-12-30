"""
Code Diff Impact Analyzer
===========================
Fetches MR diffs and uses LLM to analyze whether code changes could have
caused the observed incident (OOM, latency spike, consumer death, etc.).

Integration:
- Called from code_node after MR diffs are fetched
- Results flow into code agent findings → RCA report
"""
from __future__ import annotations

import json
import re
from typing import Optional
from pydantic import BaseModel, Field
from concurrent.futures import ThreadPoolExecutor, as_completed

from src.common.logger import get_logger
from src.prompts.code_diff_analysis import (
    CODE_DIFF_ANALYSIS_PROMPT,
    INCIDENT_PATTERN_HINTS,
    DEFAULT_PATTERN_HINTS,
)

logger = get_logger()

# ── Configuration ─────────────────────────────────────────────────────────────

# Max diff size sent to LLM per MR (chars)
MAX_DIFF_CHARS = 8000
# Max MRs to analyze per investigation
MAX_MRS_TO_ANALYZE = 3
# Files to skip in diff analysis (tests, docs, configs unlikely to cause runtime issues)
SKIP_FILE_PATTERNS = [
    r"test[s_]?/",
    r"\.test\.",
    r"_test\.",
    r"spec[s]?/",
    r"\.spec\.",
    r"\.md$",
    r"\.txt$",
    r"\.yml$",
    r"\.yaml$",
    r"\.json$",
    r"\.csproj$",
    r"\.sln$",
    r"README",
    r"CHANGELOG",
    r"LICENSE",
    r"Makefile$",
    r"Dockerfile$",
    r"\.gitignore$",
    r"\.editorconfig$",
]

# File extensions we DO want to analyze (source code)
SOURCE_EXTENSIONS = {
    ".cs", ".py", ".go", ".java", ".ts", ".js",
    ".kt", ".scala", ".rs", ".rb", ".php",
    ".fs", ".fsx",  # F#
}


# ── Output Schema ─────────────────────────────────────────────────────────────

class DiffImpactResult(BaseModel):
    """Result of analyzing a single MR diff for incident impact."""
    mr_iid: int = 0
    mr_title: str = ""
    mr_url: str = ""
    mr_author: str = ""
    mr_merged_at: str = ""
    impact_likely: bool = False
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    risk_patterns: list[str] = Field(default_factory=list)
    explanation: str = ""
    affected_paths: list[str] = Field(default_factory=list)
    estimated_impact: str = ""
    error: Optional[str] = None


class CodeDiffAnalysisResult(BaseModel):
    """Aggregate result of analyzing multiple MR diffs."""
    analyzed_count: int = 0
    high_risk_mrs: list[DiffImpactResult] = Field(default_factory=list)
    medium_risk_mrs: list[DiffImpactResult] = Field(default_factory=list)
    low_risk_mrs: list[DiffImpactResult] = Field(default_factory=list)
    summary: str = ""
    overall_confidence: float = 0.0


# ── Incident Type Detection ──────────────────────────────────────────────────

def _detect_incident_type(state: dict) -> tuple[str, str, str]:
    """Detect incident type from state signals (T0, evidence, symptoms).
    
    Returns: (incident_type, incident_details, primary_signal)
    """
    # Check T0 result
    t0_result = state.get("t0_result") or {}
    primary_signal = t0_result.get("primary_signal") or ""
    
    # Check failure chain
    failure_chain = state.get("failure_chain") or {}
    primary_root = failure_chain.get("primary_root_cause") or {}
    failure_category = primary_root.get("failure_category", "")
    
    # Check symptoms from parsed_input
    parsed = state.get("parsed_input") or {}
    symptoms = parsed.get("symptoms") or []
    
    # Combine all signals into a searchable string
    signal_text = " ".join([
        primary_signal,
        failure_category,
        " ".join(symptoms),
        str(state.get("gcp_findings", "")),
        str(state.get("k8s_findings", "")),
    ]).lower()
    
    # Map to incident type
    if "oom" in signal_text or "outofmemory" in signal_text or "memory" in signal_text:
        incident_type = "oom"
        details = f"Memory exhaustion (OOM). {primary_signal}"
    elif "consumer" in signal_text and ("death" in signal_text or "disconnect" in signal_text):
        incident_type = "consumer_death"
        details = f"Consumer death/disconnect. {primary_signal}"
    elif "latency" in signal_text or "timeout" in signal_text or "slow" in signal_text:
        incident_type = "latency"
        details = f"Latency spike/timeout. {primary_signal}"
    elif "restart" in signal_text or "crashloop" in signal_text:
        incident_type = "restart"
        details = f"Pod restart/CrashLoopBackOff. {primary_signal}"
    elif "connection" in signal_text or "refused" in signal_text:
        incident_type = "connection"
        details = f"Connection issues. {primary_signal}"
    elif "5xx" in signal_text or "500" in signal_text or "502" in signal_text:
        incident_type = "5xx"
        details = f"HTTP 5xx errors. {primary_signal}"
    else:
        incident_type = "unknown"
        details = primary_signal or "Unknown incident type"
    
    return incident_type, details, primary_signal


# ── Diff Filtering ────────────────────────────────────────────────────────────

def _should_skip_file(file_path: str) -> bool:
    """Return True if this file path should be excluded from analysis."""
    path_lower = file_path.lower()
    for pattern in SKIP_FILE_PATTERNS:
        if re.search(pattern, path_lower):
            return True
    # Also skip if no recognizable source extension
    ext = "." + path_lower.rsplit(".", 1)[-1] if "." in path_lower else ""
    if ext and ext not in SOURCE_EXTENSIONS:
        return True
    return False


def _filter_diff_content(raw_diff: str) -> str:
    """Filter a raw diff string to keep only source code changes.
    
    The raw_diff from _fetch_mr_details is a formatted string with file paths
    and diff blocks. We parse and keep only relevant source files.
    """
    if not raw_diff:
        return ""
    
    lines = raw_diff.split("\n")
    filtered_lines: list[str] = []
    current_file = ""
    include_block = False
    
    for line in lines:
        # Detect file path markers (from _fetch_mr_details format: "📄 path/to/file")
        if line.startswith("📄 "):
            current_file = line[2:].strip()
            include_block = not _should_skip_file(current_file)
            if include_block:
                filtered_lines.append(line)
        elif line.startswith("Changed files"):
            filtered_lines.append(line)
            include_block = True
        elif include_block:
            filtered_lines.append(line)
    
    result = "\n".join(filtered_lines)
    
    # Truncate to max size
    if len(result) > MAX_DIFF_CHARS:
        result = result[:MAX_DIFF_CHARS] + "\n\n[... diff truncated at 8000 chars ...]"
    
    return result


# ── Single MR Analysis ────────────────────────────────────────────────────────

def analyze_single_mr_diff(
    diff_content: str,
    mr_iid: int,
    mr_title: str,
    mr_url: str,
    mr_author: str,
    mr_merged_at: str,
    service_name: str,
    incident_type: str,
    incident_details: str,
    primary_signal: str,
) -> DiffImpactResult:
    """Analyze a single MR diff using LLM for incident impact assessment.
    
    Returns a DiffImpactResult with risk assessment.
    """
    # Filter diff to source files only
    filtered_diff = _filter_diff_content(diff_content)
    
    if not filtered_diff or len(filtered_diff.strip()) < 50:
        return DiffImpactResult(
            mr_iid=mr_iid,
            mr_title=mr_title,
            mr_url=mr_url,
            mr_author=mr_author,
            mr_merged_at=mr_merged_at,
            impact_likely=False,
            confidence=0.0,
            explanation="No source code changes found in diff (only tests/docs/config).",
        )
    
    # Get pattern hints for this incident type
    pattern_hints = INCIDENT_PATTERN_HINTS.get(incident_type, DEFAULT_PATTERN_HINTS)
    
    try:
        from src.core.llm import get_chat_llm, invoke_chain_with_retry
        
        llm = get_chat_llm()
        chain = CODE_DIFF_ANALYSIS_PROMPT | llm.with_structured_output(DiffImpactResult)
        
        result = invoke_chain_with_retry(chain, {
            "service_name": service_name,
            "incident_type": incident_type,
            "incident_details": incident_details,
            "primary_signal": primary_signal,
            "mr_title": mr_title,
            "mr_url": mr_url,
            "mr_author": mr_author,
            "mr_merged_at": mr_merged_at,
            "diff_content": filtered_diff,
            "pattern_hints": pattern_hints,
        })
        
        # Ensure MR metadata is set (LLM might not return it)
        if isinstance(result, DiffImpactResult):
            result.mr_iid = mr_iid
            result.mr_title = mr_title
            result.mr_url = mr_url
            result.mr_author = mr_author
            result.mr_merged_at = mr_merged_at
        else:
            # Handle dict response from structured output
            result = DiffImpactResult(
                mr_iid=mr_iid,
                mr_title=mr_title,
                mr_url=mr_url,
                mr_author=mr_author,
                mr_merged_at=mr_merged_at,
                **result if isinstance(result, dict) else {},
            )
        
        return result
        
    except Exception as e:
        logger.warning(f"[code_diff_analyzer] LLM analysis failed for MR !{mr_iid}: {e}")
        return DiffImpactResult(
            mr_iid=mr_iid,
            mr_title=mr_title,
            mr_url=mr_url,
            mr_author=mr_author,
            mr_merged_at=mr_merged_at,
            error=str(e)[:200],
        )


# ── Incident Time Extraction ──────────────────────────────────────────────────

def _get_incident_start_time(state: dict) -> str:
    """Extract the incident start time from state (ISO 8601 string).
    
    Checks multiple sources in priority order:
    1. time_window.start_time (canonical)
    2. incident_window.user_start
    3. parsed_input.incident_time
    """
    # 1. Canonical time_window
    time_window = state.get("time_window") or {}
    if time_window.get("start_time"):
        return time_window["start_time"]
    
    # 2. IncidentWindow object
    iw = state.get("incident_window")
    if iw and hasattr(iw, "user_start"):
        return iw.user_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    
    # 3. parsed_input.incident_time
    parsed = state.get("parsed_input") or {}
    if parsed.get("incident_time"):
        return parsed["incident_time"]
    
    return ""


def _filter_mrs_by_incident_date(mr_diffs: list[dict], incident_start: str) -> list[dict]:
    """Filter MRs to only those merged within 48h before the incident start.
    
    If incident_start is not available, returns all MRs (fallback — no filtering).
    
    Args:
        mr_diffs: List of MR diffs with 'merged_at' field
        incident_start: ISO 8601 incident start time
    
    Returns:
        Filtered list of MR diffs relevant to the incident timeframe
    """
    from datetime import datetime, timedelta, timezone
    
    if not incident_start:
        # No time context — fall back to analyzing all (up to MAX_MRS_TO_ANALYZE)
        logger.info("[code_diff_analyzer] no incident_start available, analyzing all MRs")
        return mr_diffs
    
    try:
        ts = incident_start.strip().replace("Z", "+00:00")
        incident_dt = datetime.fromisoformat(ts).astimezone(timezone.utc)
    except Exception:
        logger.warning(f"[code_diff_analyzer] could not parse incident_start: {incident_start}")
        return mr_diffs
    
    # Window: 48h before incident start → incident start
    window_start = incident_dt - timedelta(hours=48)
    
    relevant: list[dict] = []
    for mr in mr_diffs:
        merged_at = mr.get("merged_at", "")
        if not merged_at:
            # No merge date — include it (might be relevant)
            relevant.append(mr)
            continue
        
        try:
            mr_ts = merged_at.strip().replace("Z", "+00:00")
            mr_dt = datetime.fromisoformat(mr_ts).astimezone(timezone.utc)
            
            # MR merged within [incident - 48h, incident + 1h]
            # Allow 1h after incident to catch "just deployed" scenarios
            if window_start <= mr_dt <= (incident_dt + timedelta(hours=1)):
                relevant.append(mr)
            else:
                logger.debug(
                    f"[code_diff_analyzer] skipping MR !{mr.get('mr_id')} "
                    f"merged_at={merged_at} (outside 48h window)"
                )
        except Exception:
            # Can't parse date — include it as fallback
            relevant.append(mr)
    
    return relevant


# ── Multi-MR Analysis (main entry point) ─────────────────────────────────────

def analyze_mr_diffs_for_incident(
    mr_diffs: list[dict],
    service_name: str,
    state: dict,
) -> CodeDiffAnalysisResult:
    """Analyze multiple MR diffs against incident context.
    
    Only analyzes MRs that were merged within 48 hours before the incident.
    This ensures we focus on deployments that could have caused the issue.
    
    Args:
        mr_diffs: List of dicts with keys: mr_id, title, author, diff, merged_at, url
        service_name: Name of the affected service
        state: Full investigation state (for incident type detection + time window)
    
    Returns:
        CodeDiffAnalysisResult with categorized risk levels
    """
    if not mr_diffs:
        return CodeDiffAnalysisResult(summary="No MR diffs to analyze.")
    
    # Detect incident type from state
    incident_type, incident_details, primary_signal = _detect_incident_type(state)
    
    # Get incident time window for filtering MRs by date
    incident_start = _get_incident_start_time(state)
    
    # Filter MRs to only those merged within 48h before the incident
    relevant_diffs = _filter_mrs_by_incident_date(mr_diffs, incident_start)
    
    if not relevant_diffs:
        logger.info(
            f"[code_diff_analyzer] no MRs within 48h of incident for {service_name} "
            f"(incident_start={incident_start}, mr_count={len(mr_diffs)})"
        )
        return CodeDiffAnalysisResult(
            summary=f"No MRs found merged within 48h before incident start ({incident_start or 'unknown'}).",
        )
    
    logger.info(
        f"[code_diff_analyzer] analyzing {len(relevant_diffs)}/{len(mr_diffs)} MRs "
        f"within 48h of incident for incident_type={incident_type} service={service_name} "
        f"incident_start={incident_start}"
    )
    
    # Limit to top N MRs
    diffs_to_analyze = relevant_diffs[:MAX_MRS_TO_ANALYZE]
    
    # Analyze in parallel (each MR is independent)
    results: list[DiffImpactResult] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {}
        for mr in diffs_to_analyze:
            mr_iid = mr.get("mr_id") or mr.get("mr_iid") or 0
            future = pool.submit(
                analyze_single_mr_diff,
                diff_content=mr.get("diff", ""),
                mr_iid=mr_iid,
                mr_title=mr.get("title", ""),
                mr_url=mr.get("url", ""),
                mr_author=mr.get("author", ""),
                mr_merged_at=mr.get("merged_at", ""),
                service_name=service_name,
                incident_type=incident_type,
                incident_details=incident_details,
                primary_signal=primary_signal,
            )
            futures[future] = mr_iid
        
        for future in as_completed(futures):
            mr_iid = futures[future]
            try:
                result = future.result()
                results.append(result)
            except Exception as e:
                logger.warning(f"[code_diff_analyzer] failed for MR !{mr_iid}: {e}")
                results.append(DiffImpactResult(
                    mr_iid=mr_iid, error=str(e)[:200]
                ))
    
    # Categorize by risk level
    high_risk = [r for r in results if r.impact_likely and r.confidence >= 0.7]
    medium_risk = [r for r in results if r.impact_likely and 0.4 <= r.confidence < 0.7]
    low_risk = [r for r in results if not r.impact_likely or r.confidence < 0.4]
    
    # Safety: if LLM says impact_likely but gives no risk_patterns, demote to low
    # This prevents false blame from vague "might be related" answers
    promoted_to_low = []
    for r in high_risk[:]:
        if not r.risk_patterns:
            high_risk.remove(r)
            promoted_to_low.append(r)
    for r in medium_risk[:]:
        if not r.risk_patterns:
            medium_risk.remove(r)
            promoted_to_low.append(r)
    low_risk.extend(promoted_to_low)
    if promoted_to_low:
        logger.info(
            f"[code_diff_analyzer] demoted {len(promoted_to_low)} MRs to low_risk "
            f"(impact_likely=true but no specific risk_patterns)"
        )
    
    # Build summary
    summary_parts = []
    if high_risk:
        for r in high_risk:
            patterns_str = "; ".join(r.risk_patterns[:3]) if r.risk_patterns else "unspecified risk"
            summary_parts.append(
                f"⚠️ HIGH RISK: MR !{r.mr_iid} \"{r.mr_title}\" (merged {r.mr_merged_at[:10] if r.mr_merged_at else '?'}) — "
                f"{patterns_str} (confidence: {r.confidence:.0%})"
            )
    if medium_risk:
        for r in medium_risk:
            patterns_str = "; ".join(r.risk_patterns[:2]) if r.risk_patterns else "possible risk"
            summary_parts.append(
                f"⚡ MEDIUM RISK: MR !{r.mr_iid} \"{r.mr_title}\" (merged {r.mr_merged_at[:10] if r.mr_merged_at else '?'}) — "
                f"{patterns_str} (confidence: {r.confidence:.0%})"
            )
    if not high_risk and not medium_risk:
        summary_parts.append(
            f"No high-risk code changes identified in {len(results)} MRs merged near incident time."
        )
    
    # Overall confidence: highest individual result
    all_confidences = [r.confidence for r in results if r.impact_likely]
    overall_confidence = max(all_confidences) if all_confidences else 0.0
    
    return CodeDiffAnalysisResult(
        analyzed_count=len(results),
        high_risk_mrs=high_risk,
        medium_risk_mrs=medium_risk,
        low_risk_mrs=low_risk,
        summary="\n".join(summary_parts),
        overall_confidence=overall_confidence,
    )


def format_diff_analysis_for_rca(analysis: CodeDiffAnalysisResult) -> str:
    """Format the diff analysis result as a human-readable section for RCA output."""
    if not analysis or analysis.analyzed_count == 0:
        return ""
    
    lines = ["## Code Change Impact Analysis\n"]
    
    for r in analysis.high_risk_mrs + analysis.medium_risk_mrs:
        risk_label = "HIGH RISK" if r.confidence >= 0.7 else "MEDIUM RISK"
        lines.append(f"**MR !{r.mr_iid}: \"{r.mr_title}\"** (merged {r.mr_merged_at[:10] if r.mr_merged_at else '?'})")
        lines.append(f"- ⚠️ {risk_label} (confidence: {r.confidence:.0%})")
        for pattern in r.risk_patterns:
            lines.append(f"- Risk: {pattern}")
        if r.explanation:
            lines.append(f"- Impact: {r.explanation}")
        if r.estimated_impact:
            lines.append(f"- Estimated effect: {r.estimated_impact}")
        if r.affected_paths:
            lines.append(f"- Affected: {', '.join(r.affected_paths[:5])}")
        lines.append("")
    
    if not analysis.high_risk_mrs and not analysis.medium_risk_mrs:
        lines.append("No high-risk code changes identified in recent MRs.\n")
    
    return "\n".join(lines)
