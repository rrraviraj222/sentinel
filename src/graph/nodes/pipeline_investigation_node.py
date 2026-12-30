"""Pipeline Investigation Node.

Graph node that runs the pipeline failure investigation flow.
Triggered when intent = pipeline_failure.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState
from src.core.config import PIPELINE_INVESTIGATION_ENABLED

logger = get_logger()


@safe_node("pipeline_investigation", fallback={"pipeline_report": None, "final_answer": "Pipeline investigation failed. Please try again."})
def pipeline_investigation_node(state: IncidentState) -> dict:
    """Investigate a CI/CD pipeline failure.

    Extracts pipeline URL/ID from user input, runs the full investigation flow,
    and returns a structured report.
    """
    if not PIPELINE_INVESTIGATION_ENABLED:
        return {
            "final_answer": "Pipeline investigation is disabled. Set PIPELINE_INVESTIGATION_ENABLED=true to enable.",
            "pipeline_report": None,
        }

    raw_input = state.get("raw_input", "")
    if not raw_input:
        return {
            "final_answer": "No input provided for pipeline investigation.",
            "pipeline_report": None,
        }

    # Parse pipeline reference from user input
    from src.intelligence.pipeline.url_parser import parse_pipeline_url

    parsed = parse_pipeline_url(raw_input)
    if not parsed:
        return {
            "final_answer": (
                "Could not find a pipeline reference in your message. "
                "Please provide a GitLab pipeline URL or pipeline ID.\n\n"
                "Examples:\n"
                "- `https://gitlab.com/org/project/-/pipelines/12345`\n"
                "- `pipeline #12345`\n"
                "- `why is pipeline 12345 failing?`"
            ),
            "pipeline_report": None,
        }

    project_path, pipeline_id = parsed
    logger.info(f"[pipeline_investigation] investigating {project_path}#{pipeline_id}")

    # Run the investigation
    from src.intelligence.pipeline.investigator import investigate_pipeline

    report = investigate_pipeline(project_path, pipeline_id)

    if not report:
        return {
            "final_answer": f"Could not investigate pipeline #{pipeline_id} in `{project_path}`. The pipeline may not exist or you may not have access.",
            "pipeline_report": None,
            "pipeline_id": str(pipeline_id),
            "pipeline_project": project_path,
        }

    # Build the final answer from the report
    final_answer = _format_pipeline_answer(report)

    return {
        "final_answer": final_answer,
        "pipeline_report": report.model_dump(),
        "pipeline_id": str(report.pipeline_id),
        "pipeline_project": project_path,
        "pipeline_url": report.pipeline_url,
        "confidence": report.confidence,
    }


def _format_pipeline_answer(report) -> str:
    """Format PipelineFailureReport into a readable markdown answer."""
    lines = []

    # Header
    status_emoji = "🔴" if report.failure_type != "none" else "✅"
    lines.append(f"## {status_emoji} Pipeline #{report.pipeline_id}")
    lines.append(f"**Branch:** `{report.branch}` · **Trigger:** {report.trigger}")
    if report.commit.get("sha"):
        lines.append(f"**Commit:** `{report.commit['sha'][:8]}`")
    lines.append("")

    # Failed jobs
    if report.failed_jobs:
        lines.append(f"### Failed Jobs ({len(report.failed_jobs)})")
        for job in report.failed_jobs:
            name = job.get("name", "?")
            stage = job.get("stage", "?")
            duration = job.get("duration", 0)
            try:
                lines.append(f"- **{name}** [{stage}] — {float(duration):.0f}s")
            except (ValueError, TypeError):
                lines.append(f"- **{name}** [{stage}] — {duration}s")
        lines.append("")

    # What failed
    if report.failure_summary:
        lines.append("### What Failed")
        lines.append(report.failure_summary)
        lines.append("")

    # Root cause
    if report.root_cause:
        lines.append("### Root Cause")
        if report.root_service:
            lines.append(f"**Service:** `{report.root_service}`")
        lines.append(report.root_cause)
        lines.append("")

    # Trace link
    if report.trace_url:
        lines.append(f"🔗 [View in GCP Trace Explorer]({report.trace_url})")
        lines.append("")

    # Regression
    if report.was_passing_before is not None:
        lines.append("### Regression Detection")
        if report.was_passing_before:
            lines.append("✅ This pipeline **was passing** before")
            if report.regression_commit:
                lines.append(f"❌ Likely broken by commit `{report.regression_commit}`")
            if report.last_green_pipeline:
                lines.append(f"Last green: pipeline #{report.last_green_pipeline}")
        else:
            lines.append("❌ No recent successful run found for this branch")
        if report.is_flaky:
            lines.append("⚠️ This test appears **flaky** (intermittent pass/fail)")
        lines.append("")

    # Recommendations
    if report.recommendations:
        lines.append("### Recommendations")
        for rec in report.recommendations:
            lines.append(f"- {rec}")
        lines.append("")

    # Next steps
    if report.next_steps:
        lines.append("### Next Steps")
        for step in report.next_steps:
            lines.append(f"1. {step}")
        lines.append("")

    # Evidence
    if report.evidence:
        lines.append("### Evidence")
        sev_icons = {"critical": "🔴", "error": "🟠", "warning": "🟡", "info": "⚪"}
        for ev in report.evidence[:10]:
            if isinstance(ev, dict):
                src = ev.get("source", "?")
                sev = ev.get("severity", "info")
                summary = ev.get("summary", "") or ev.get("signal_type", "") or ""
                if not summary.strip():
                    continue  # Skip evidence items with no content
                icon = sev_icons.get(sev, "⚪")
                service = ev.get("service", "")
                svc_label = f" ({service})" if service else ""
                lines.append(f"- {icon} **[{src}]**{svc_label} {summary}")
        lines.append("")

    # Confidence
    conf_emoji = {"high": "🟢", "medium": "🟡", "low": "🔴"}.get(report.confidence, "⚪")
    lines.append(f"**Confidence:** {conf_emoji} {report.confidence.upper()}")

    # Pipeline link
    if report.pipeline_url:
        lines.append(f"\n🔗 [View Pipeline]({report.pipeline_url})")

    return "\n".join(lines)
