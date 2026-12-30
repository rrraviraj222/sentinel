"""
Code/GitLab Direct Fetcher — no LLM synthesis.
Used for: show recent mrs, show last deployment, show changed files, explain architecture

All fetchers read state["_code_context"] for resolved gitlab_name, repo_url, branch.
That context is set once by _resolve_code_context() in direct_agent_graph._classify_node.
"""
from __future__ import annotations
from pathlib import Path
from src.common.logger import get_logger

logger = get_logger()


def _get_gitlab_name(state: dict) -> str:
    """Get resolved gitlab service name from _code_context, with fallbacks."""
    code_ctx = state.get("_code_context") or {}
    if code_ctx.get("gitlab_name"):
        return code_ctx["gitlab_name"]
    parsed = state.get("parsed_input") or {}
    return state.get("resolved_gitlab_name") or parsed.get("service_name") or state.get("canonical_service_name") or ""


def _filter_mr_text_by_date(text: str, after: str, before: str) -> str:
    """Filter pre-formatted MR text lines, keeping only MRs whose Date falls within [after, before]."""
    import re
    after_date = after[:10] if after else ""
    before_date = before[:10] if before else ""
    lines = text.split("\n")
    out = []
    skip_block = False
    for line in lines:
        # MR entry starts with "- !"
        if line.strip().startswith("- !"):
            skip_block = False
            out.append(line)
        elif "Date:" in line:
            # Extract date from "  ... | Date: 2026-06-15"
            m = re.search(r'Date:\s*(\d{4}-\d{2}-\d{2})', line)
            if m:
                mr_date = m.group(1)
                if (after_date and mr_date < after_date) or (before_date and mr_date > before_date):
                    # Remove the MR entry (last added line + this line)
                    skip_block = True
                    if out and out[-1].strip().startswith("- !"):
                        out.pop()
                    continue
            out.append(line)
        elif skip_block:
            continue
        else:
            out.append(line)
    return "\n".join(out)


def fetch_architecture(state: dict) -> dict | None:
    """Fetch repo tree and generate architecture explanation using LLM."""
    try:
        gitlab_name = _get_gitlab_name(state)

        if not gitlab_name or gitlab_name == "unknown":
            return _finding("No service specified",
                            "Specify a service. Example: `explain architecture of catalog-api`", "low")

        # Find cached repo tree
        toc_text = _load_repo_tree(gitlab_name)
        if not toc_text:
            return _finding(f"No repo tree cached for {gitlab_name}",
                            f"Repo tree not found. Run `python scripts/setup_fresh.py` or check GitLab access for `{gitlab_name}`.",
                            "low")

        # Use LLM to explain the architecture from the tree
        question = state.get("raw_input") or state.get("direct_question") or f"explain the code architecture of {gitlab_name}"
        summary = _explain_with_llm(gitlab_name, toc_text, question)

        sections = [
            {"title": f"Repo Tree — {gitlab_name}", "type": "raw",
             "content": toc_text[:3000], "collapsed": True},
        ]

        return _finding(summary, sections, "high",
                        next_checks=[f"show recent mrs for {gitlab_name}",
                                     f"show topology for {gitlab_name}"])

    except Exception as e:
        logger.warning(f"[fetch_architecture] failed: {e}")
        return None


def _load_repo_tree(service: str) -> str:
    """Load cached .toc.txt for a service. Tries multiple name variants."""
    search_dirs = []
    for fallback in [
        Path("src/cache/repo_trees"),
        Path("cache/repo_trees"),
    ]:
        if fallback.exists() and fallback not in search_dirs:
            search_dirs.append(fallback)

    # Try exact name, then common variants
    variants = [service, service.replace("-", ""), service.replace("_", "-")]
    for d in search_dirs:
        for name in variants:
            toc_file = d / f"{name}.toc.txt"
            if toc_file.exists():
                return toc_file.read_text(encoding="utf-8")
    return ""


def _explain_with_llm(service: str, toc_text: str, question: str) -> str:
    """Use LLM to explain architecture from repo tree."""
    try:
        from src.core.llm import invoke_bedrock_raw

        prompt = (
            f"You are a senior engineer. Given the file tree of the `{service}` service, "
            f"explain its code architecture clearly and concisely.\n\n"
            f"User question: {question}\n\n"
            f"File tree:\n{toc_text[:4000]}\n\n"
            "Provide:\n"
            "1. What the service does (one sentence)\n"
            "2. Tech stack\n"
            "3. Module/layer breakdown (what each top-level folder does)\n"
            "4. Key data flow\n"
            "5. External dependencies (inferred from folder names)\n\n"
            "Be specific to THIS service. Do not guess — only state what the tree shows."
        )
        return invoke_bedrock_raw(prompt, max_tokens=1500)
    except Exception as e:
        logger.warning(f"[_explain_with_llm] failed: {e}")
        # Fallback: return raw tree with basic header
        return f"Architecture of `{service}` (from repo tree):\n\n```\n{toc_text[:2000]}\n```"


def fetch_mrs(state: dict) -> dict | None:
    """Fetch recent merged MRs for a service."""
    try:
        from src.integrations.gitlab.gitlab import search_recent_mrs

        gitlab_name = _get_gitlab_name(state)

        if not gitlab_name or gitlab_name == "unknown":
            return _finding("No service specified",
                            "Specify a service. Example: `show recent mrs for catalog-api`", "low")

        # Build time filter from _code_context or parsed_input
        code_ctx = state.get("_code_context") or {}
        parsed = state.get("parsed_input") or {}
        created_after = parsed.get("incident_time") or code_ctx.get("incident_time") or ""
        created_before = parsed.get("incident_end_time") or ""

        invoke_params = {"service_name": gitlab_name, "state": "merged", "limit": 10}
        if created_after:
            invoke_params["created_after"] = created_after
        if created_before:
            invoke_params["created_before"] = created_before

        logger.info(f"[fetch_mrs] service={gitlab_name} after={created_after[:10] if created_after else 'none'} before={created_before[:10] if created_before else 'none'}")
        mrs = search_recent_mrs.invoke(invoke_params)

        # String response — could be error or pre-formatted MR text
        if isinstance(mrs, str):
            if "no repo found" in mrs.lower() or "error" in mrs.lower():
                return _finding(f"No MRs found for {gitlab_name}", mrs[:500], "low")
            # Success: pre-formatted MR text — filter by merge date if time window set
            if created_after or created_before:
                mrs = _filter_mr_text_by_date(mrs, created_after, created_before)
            return _finding(
                f"MRs for {gitlab_name}",
                [{"title": f"Recent MRs — {gitlab_name}", "type": "raw", "content": mrs[:3000], "collapsed": False}],
                "high",
                next_checks=["Review MR diffs for risky changes", "Check deployment timing vs incident start"],
            )

        if not isinstance(mrs, list) or not mrs:
            return _finding(f"No MRs found for {gitlab_name}", "No merged MRs found.", "low")

        sections = []
        mr_items = []
        for mr in mrs[:10]:
            title  = mr.get("title") or ""
            author = mr.get("author") or ""
            date   = (mr.get("merged_at") or mr.get("updated_at") or "")[:10]
            mr_id  = mr.get("iid") or mr.get("id") or ""
            mr_items.append(f"!{mr_id} {date} — {title} ({author})")

        sections.append({
            "title": f"Recent MRs ({len(mrs)})",
            "type": "summary",
            "content": mr_items,
            "collapsed": False,
        })
        sections.append({
            "title": "Raw",
            "type": "raw",
            "content": str(mrs)[:2000],
            "collapsed": True,
        })

        summary_text = f"{len(mrs)} recent MRs for {gitlab_name}"
        next_checks = [
            "Review MR diffs for risky changes",
            "Check deployment timing vs incident start",
        ]
        return _finding(summary_text, sections, "high", next_checks)

    except Exception as e:
        logger.warning(f"[fetch_mrs] failed: {e}")
        return None


def fetch_deployment(state: dict) -> dict | None:
    """Fetch recent deployment/pipeline info for a service."""
    try:
        from src.integrations.gitlab.gitlab import search_recent_mrs

        gitlab_name = _get_gitlab_name(state)

        if not gitlab_name or gitlab_name == "unknown":
            return _finding("No service specified",
                            "Specify a service. Example: `show last deployment for catalog-api`", "low")

        logger.info(f"[fetch_deployment] service={gitlab_name}")
        mrs = search_recent_mrs.invoke({"service_name": gitlab_name, "state": "merged", "limit": 5})

        # Handle string responses (error or formatted)
        if isinstance(mrs, str):
            if "no repo found" in mrs.lower() or "error" in mrs.lower():
                return _finding(f"No recent deployments found for {gitlab_name}", mrs[:500], "low")
            return _finding(
                f"Recent deployments for {gitlab_name}",
                [{"title": f"Deployments — {gitlab_name}", "type": "raw", "content": mrs[:3000], "collapsed": False}],
                "high",
                next_checks=["Check if deployment timing correlates with incident"],
            )

        if not isinstance(mrs, list) or not mrs:
            return _finding(f"No recent deployments found for {gitlab_name}",
                            "No merged MRs found in recent history.", "low")

        last = mrs[0]
        title  = last.get("title") or ""
        author = last.get("author") or ""
        date   = (last.get("merged_at") or "")[:19].replace("T", " ")
        mr_id  = last.get("iid") or last.get("id") or ""

        sections = [
            {"title": "Last Deployment", "type": "summary",
             "content": f"!{mr_id} merged {date}\n{title}\nBy: {author}",
             "collapsed": False},
            {"title": f"Recent Deployments ({len(mrs)})", "type": "summary",
             "content": [f"!{m.get('iid','')} {(m.get('merged_at','')[:10])} — {m.get('title','')}"
                         for m in mrs],
             "collapsed": False},
        ]

        summary_text = f"Last deployment for {gitlab_name}: !{mr_id} on {date[:10]}"
        return _finding(summary_text, sections, "high",
                        next_checks=["Check if deployment timing correlates with incident"])

    except Exception as e:
        logger.warning(f"[fetch_deployment] failed: {e}")
        return None


def _finding(summary: str, sections, confidence: str, next_checks: list = None) -> dict:
    return {
        "code_findings": {
            "issue": summary, "summary": summary,
            "suspected_root_cause": "", "confidence": confidence,
            "severity": "info", "evidence": [], "limitations": [],
            "agent": "code", "_query_type": "code_direct",
            "_code_direct": {
                "summary": summary,
                "sections": sections if isinstance(sections, list) else [],
                "next_checks": next_checks or [],
            },
        }
    }
