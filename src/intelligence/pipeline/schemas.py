"""Pydantic schemas for pipeline failure investigation.

Used for:
- Structured LLM output (Tier 2 parsing)
- Investigation results
- Final report
"""

from pydantic import BaseModel, Field
from typing import Optional, Literal


class FailureGroup(BaseModel):
    """A group of related failures (same probable root cause)."""
    group_id: str = Field(description="Short identifier for this failure group")
    test_names: list[str] = Field(default_factory=list, description="Test names/scenarios that failed")
    endpoint: Optional[str] = Field(default=None, description="Primary failing endpoint URL")
    error_message: str = Field(description="Primary error message")
    trace_ids: list[str] = Field(default_factory=list, description="Trace IDs associated with this group")
    actual_status: Optional[int] = Field(default=None, description="HTTP status code received")
    expected_status: Optional[int] = Field(default=None, description="HTTP status code expected")
    is_upstream_error: bool = Field(default=False, description="Whether x-upstream-error header present")
    probable_service: Optional[str] = Field(default=None, description="Service likely responsible")
    response_snippet: Optional[str] = Field(default=None, description="Relevant response body snippet")


class LLMParsedFailures(BaseModel):
    """Tier 2 LLM output: interpreted failures from a CI log."""
    job_name: str = Field(description="Name of the CI job that failed")
    total_tests_run: Optional[int] = Field(default=None, description="Total tests executed if detectable")
    total_tests_failed: Optional[int] = Field(default=None, description="Total tests that failed if detectable")
    failure_groups: list[FailureGroup] = Field(
        description="Failures grouped by probable root cause. Same service/endpoint = same group."
    )
    commit_sha: Optional[str] = Field(default=None, description="Commit SHA that triggered pipeline")
    commit_message: Optional[str] = Field(default=None, description="Commit message if visible in log")
    overall_summary: str = Field(
        description="One-sentence summary of what went wrong in this job"
    )


class InvestigationResult(BaseModel):
    """Result of investigating a single failure group."""
    group_id: str = Field(description="Matches FailureGroup.group_id")
    trace_found: bool = Field(default=False, description="Whether trace investigation yielded results")
    failing_service: Optional[str] = Field(default=None, description="Service identified as root cause")
    error_time: Optional[str] = Field(default=None, description="When the error occurred")
    logs_summary: Optional[str] = Field(default=None, description="Summary of relevant logs found")
    pod_state: Optional[str] = Field(default=None, description="Pod health at failure time")
    recent_changes: Optional[str] = Field(default=None, description="Recent MRs/commits to the failing service")
    metrics_summary: Optional[str] = Field(default=None, description="Relevant metrics (latency, errors, etc)")
    similar_incidents: list[str] = Field(default_factory=list, description="Similar past incidents")
    trace_note: Optional[str] = Field(default=None, description="Note if trace path was skipped (e.g., retention)")
    rca_summary: Optional[str] = Field(default=None, description="Root cause analysis from full investigation")
    root_service: Optional[str] = Field(default=None, description="Root service identified by dependency pivot")
    fix_recommendation: Optional[str] = Field(default=None, description="Short/long term fix from full investigation")
    dependency_root: Optional[str] = Field(default=None, description="Dependency pivot result")
    evidence_items: list[dict] = Field(default_factory=list, description="Structured evidence backing the claims")


class RegressionInfo(BaseModel):
    """Regression detection results."""
    was_passing_before: bool = Field(description="Whether this pipeline was passing recently")
    last_green_pipeline_id: Optional[int] = Field(default=None, description="Last successful pipeline ID")
    last_green_date: Optional[str] = Field(default=None, description="When it last passed")
    regression_commit: Optional[str] = Field(default=None, description="Commit that likely broke it")
    is_flaky: bool = Field(default=False, description="Whether the test appears flaky (intermittent pass/fail)")
    recent_results: list[str] = Field(
        default_factory=list,
        description="Last N pipeline results: ['pass', 'fail', 'pass', ...]"
    )


class PipelineFailureReport(BaseModel):
    """Final synthesized report for a pipeline failure investigation."""
    pipeline_id: int = Field(description="GitLab pipeline ID")
    pipeline_url: str = Field(description="Full pipeline URL")
    branch: str = Field(description="Git branch/ref")
    trigger: str = Field(description="Pipeline trigger source: schedule, push, api, merge_request")
    commit: dict = Field(default_factory=dict, description="Commit info: {sha, message, author}")

    failed_jobs: list[dict] = Field(
        default_factory=list,
        description="Failed jobs: [{name, stage, duration}]"
    )

    failure_summary: str = Field(
        description="Plain-language summary of what failed and why"
    )

    # Display label — assigned AFTER investigation, NOT a routing decision
    failure_type: str = Field(
        description="Display label for UI: api_assertion, build, deploy, auth, infra, timeout, flaky"
    )

    # For API failures
    failing_endpoint: Optional[str] = Field(default=None)
    upstream_service: Optional[str] = Field(default=None)
    upstream_error: Optional[str] = Field(default=None)
    trace_url: Optional[str] = Field(default=None)

    # Root cause
    root_cause: Optional[str] = Field(default=None)
    root_service: Optional[str] = Field(default=None)
    evidence: list[dict] = Field(default_factory=list)

    # Regression
    was_passing_before: Optional[bool] = Field(default=None)
    last_green_pipeline: Optional[str] = Field(default=None)
    regression_commit: Optional[str] = Field(default=None)
    is_flaky: bool = Field(default=False)

    # Recommendations
    recommendations: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)

    confidence: Literal["low", "medium", "high"] = Field(default="low")
