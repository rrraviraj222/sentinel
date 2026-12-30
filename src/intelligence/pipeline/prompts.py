"""LLM prompts for pipeline failure investigation.

Tier 2: LLM interprets WHAT failed and WHY from CI logs.
Synthesis: Combines all investigation results into a coherent report.
"""

from langchain_core.prompts import ChatPromptTemplate

# ── Tier 2: Failure Extraction ─────────────────────────────────────────────────

FAILURE_EXTRACTION_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are a CI/CD log analyst. Your job is to extract structured failure information from a CI job log.

RULES:
1. Identify ALL distinct failures in the log (there may be multiple).
2. Group failures by probable root cause — if multiple tests fail because the same service/endpoint is down, they are ONE group.
3. Extract trace IDs, endpoints, status codes, and error messages for each group.
4. Be precise: quote the actual error messages, don't paraphrase.
5. If you can identify the service responsible, include it.

IMPORTANT:
- A single service being down can cause many test failures. Group them.
- Look for patterns: same endpoint, same error code, same service name.
- Trace IDs are the most valuable signal — always extract them.

Output MUST be valid JSON matching the schema provided."""),
    ("human", """CI Job: {job_name}
Pipeline: {pipeline_id} on branch {branch}

=== EXTRACTED SIGNALS (from regex) ===
Trace IDs found: {trace_ids}
Error status codes: {status_codes}
Endpoint URLs: {endpoints}
Upstream error detected: {is_upstream}
Connection errors: {connection_errors}
Auth errors: {auth_errors}
Timeout detected: {timeout}

=== LOG CONTENT (last 50KB) ===
{log_content}

Analyze this log and extract all failure groups."""),
])

# ── Synthesis: Final Report ────────────────────────────────────────────────────

PIPELINE_SYNTHESIS_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are a senior SRE synthesizing a pipeline failure investigation report.

You are given:
1. Pipeline metadata (branch, trigger, commit)
2. Failed jobs and their parsed failures
3. Investigation results for each failure group (traces, logs, pod state, etc.)
4. Regression detection results

Your job:
- Write a clear, actionable failure summary (plain language, no jargon overload)
- Identify the root cause service and what went wrong
- Assign a failure_type label (api_assertion, build, deploy, auth, infra, timeout, flaky)
- Provide concrete next steps for the engineer
- Set confidence level based on evidence quality

RULES:
- failure_type is a DISPLAY LABEL only. Pick the one that best describes the failure for a human reader.
- If multiple failure groups point to the same root cause, say so.
- If evidence is thin (no traces, no logs), say confidence is "low" and explain what's missing.
- Keep failure_summary under 100 words.
- Recommendations should be specific and actionable (not "check logs" — say WHERE and WHAT to look for).

Output MUST be valid JSON matching the PipelineFailureReport schema."""),
    ("human", """=== PIPELINE METADATA ===
Pipeline ID: {pipeline_id}
URL: {pipeline_url}
Branch: {branch}
Trigger: {trigger}
Commit: {commit_sha} — {commit_message}
Author: {commit_author}
Created: {created_at}

=== FAILED JOBS ===
{failed_jobs_summary}

=== FAILURE GROUPS & INVESTIGATION RESULTS ===
{investigation_results}

=== REGRESSION DETECTION ===
{regression_info}

Synthesize the final pipeline failure report."""),
])

# ── Intent Detection ───────────────────────────────────────────────────────────

PIPELINE_INTENT_PATTERNS = [
    # URL pattern
    r"gitlab\.com/.+/-/pipelines/\d+",
    # Explicit pipeline mention
    r"pipeline\s*[#]?\d+",
    r"(why|check|what).*(pipeline|CI|build|e2e).*(fail|broke|red|error)",
    # Test framework mentions + failure
    r"(karate|cypress|jest|pytest|e2e)\s+(test|suite)?\s*(fail|broke|error|red)",
    # Generic CI failure
    r"(CI|CD|build)\s+(is|are|keeps?)\s+(broken|failing|red)",
]
