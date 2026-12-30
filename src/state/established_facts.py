"""
Established Facts Store
========================
Maintains a session-level store of proven facts across investigation prompts.
Once a fact is established (backed by evidence), it cannot be contradicted
by subsequent LLM calls without explicit conflict acknowledgment.

Facts are:
- Locked once evidence confirms them (e.g., OOMKilled with exit code 137)
- Carried between graph invocations via session state
- Used by T0 detection and dependency pivot to prevent contradictions
- Surfaced in the RCA to show factual consistency

Fact schema:
{
    "id":         str,   # unique fact ID
    "type":       str,   # "root_cause" | "pod_state" | "timeline_anchor" | "service_state"
    "service":    str,
    "statement":  str,   # human-readable fact
    "evidence":   list[str],  # evidence IDs or summaries backing this fact
    "confidence": float, # 0.0-1.0
    "timestamp":  str,   # when the fact was established (ISO)
    "locked":     bool,  # if True, subsequent findings cannot override
}
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from src.common.logger import get_logger

logger = get_logger()

# Minimum confidence to lock a fact
_LOCK_THRESHOLD = 0.70


def _safe_int(value) -> int:
    """Safely convert to int, returning 0 on failure."""
    try:
        return int(value)
    except (ValueError, TypeError):
        return 0

# Fact types
ROOT_CAUSE = "root_cause"
POD_STATE = "pod_state"
TIMELINE_ANCHOR = "timeline_anchor"
SERVICE_STATE = "service_state"
DEPLOYMENT_EVENT = "deployment_event"


def build_facts_from_investigation(state: dict) -> list[dict]:
    """
    Extract established facts from a completed investigation state.
    Called after each graph invocation to persist proven findings.
    """
    facts: list[dict] = []
    now = datetime.now(timezone.utc).isoformat()

    # Fact 1: T0 candidate (root cause signal)
    t0 = state.get("t0_candidate") or {}
    if t0.get("t0_service") and t0.get("t0_signal"):
        t0_conf = t0.get("confidence_score", 0.0)
        if isinstance(t0_conf, str):
            t0_conf = {"high": 0.85, "medium": 0.55, "low": 0.30}.get(t0_conf, 0.30)
        facts.append({
            "id": f"t0_{t0['t0_service']}_{t0['t0_signal']}",
            "type": ROOT_CAUSE,
            "service": t0["t0_service"],
            "statement": (
                f"{t0.get('t0_component') or t0['t0_service']} experienced "
                f"{t0['t0_signal'].upper()} at {t0.get('t0_timestamp', 'unknown time')}"
            ),
            "evidence": [
                s.get("summary", "")[:100]
                for s in (t0.get("supporting_evidence") or [])[:3]
            ],
            "confidence": float(t0_conf),
            "timestamp": now,
            "locked": float(t0_conf) >= _LOCK_THRESHOLD,
        })

    # Fact 2: Dependency pivot result
    pivot = state.get("dependency_pivot_result") or {}
    if pivot.get("root_service") and pivot.get("pivot_count", 0) > 0:
        pivot_conf = {"high": 0.85, "medium": 0.55, "low": 0.30}.get(
            pivot.get("confidence", "low"), 0.30
        )
        chain_str = " → ".join(
            c.get("service", "") for c in (pivot.get("causal_chain") or [])
        )
        facts.append({
            "id": f"pivot_{pivot['root_service']}",
            "type": ROOT_CAUSE,
            "service": pivot["root_service"],
            "statement": (
                f"Dependency pivot identified {pivot['root_service']} as root cause "
                f"after {pivot['pivot_count']} pivot(s). Chain: {chain_str}"
            ),
            "evidence": [pivot.get("reason", "")[:200]],
            "confidence": pivot_conf,
            "timestamp": now,
            "locked": pivot_conf >= _LOCK_THRESHOLD,
        })

    # Fact 3: Pod state from K8s findings
    k8s = state.get("k8s_findings") or {}
    if isinstance(k8s, dict):
        restart_count = k8s.get("restart_count", 0)
        oom_killed = k8s.get("oom_killed", False)
        pod_status = k8s.get("pod_status", "")

        if oom_killed or (isinstance(k8s.get("suspected_root_cause"), str) and
                          "oom" in k8s.get("suspected_root_cause", "").lower()):
            # Use component (pod prefix) for granularity — different pods can have different states
            component = (
                k8s.get("component") or k8s.get("pod_name", "").rsplit("-", 2)[0]
                or state.get("active_service", "unknown")
            )
            facts.append({
                "id": f"pod_oom_{component}",
                "type": POD_STATE,
                "service": state.get("active_service") or "",
                "component": component,
                "statement": (
                    f"Pod {component} was OOMKilled (restarts={restart_count}). "
                    f"This is a confirmed resource exhaustion event."
                ),
                "evidence": [k8s.get("suspected_root_cause", "")[:200]],
                "confidence": 0.95,  # K8s events are highly reliable
                "timestamp": now,
                "locked": True,
            })
        elif _safe_int(restart_count) > 0:
            component = (
                k8s.get("component") or k8s.get("pod_name", "").rsplit("-", 2)[0]
                or state.get("active_service", "unknown")
            )
            facts.append({
                "id": f"pod_restarts_{component}",
                "type": POD_STATE,
                "service": state.get("active_service") or "",
                "component": component,
                "statement": (
                    f"Pod {component} had {restart_count} restart(s). Status: {pod_status}"
                ),
                "evidence": [k8s.get("suspected_root_cause", "")[:200]],
                "confidence": 0.90,
                "timestamp": now,
                "locked": True,
            })
        elif pod_status and "running" in str(pod_status).lower():
            component = (
                k8s.get("component") or k8s.get("pod_name", "").rsplit("-", 2)[0]
                or state.get("active_service", "unknown")
            )
            facts.append({
                "id": f"pod_running_{component}",
                "type": POD_STATE,
                "service": state.get("active_service") or "",
                "component": component,
                "statement": (
                    f"Pod {component} is currently Running with 0 restarts in investigation window."
                ),
                "evidence": [f"pod_status={pod_status}"],
                "confidence": 0.90,
                "timestamp": now,
                "locked": True,
            })

    # Fact 4: Timeline anchor (first failure event)
    timeline = state.get("timeline_events") or state.get("timeline") or []
    if timeline and isinstance(timeline, list) and len(timeline) > 0:
        first = timeline[0] if isinstance(timeline[0], dict) else {}
        if first.get("timestamp"):
            facts.append({
                "id": f"timeline_first_{first.get('service', 'unknown')}",
                "type": TIMELINE_ANCHOR,
                "service": first.get("service", ""),
                "statement": (
                    f"First failure signal at {first.get('timestamp')}: "
                    f"{first.get('event', '')[:100]}"
                ),
                "evidence": [first.get("event", "")[:200]],
                "confidence": 0.80,
                "timestamp": now,
                "locked": False,
            })

    return facts


def merge_facts(existing: list[dict], new_facts: list[dict]) -> list[dict]:
    """
    Merge new facts into existing fact store.

    Rules:
    - Locked facts CANNOT be overridden by new facts of the same type/service
    - If a new fact contradicts a locked fact, mark the contradiction
    - Higher confidence new facts can upgrade unlocked facts
    """
    by_id: dict[str, dict] = {f["id"]: f for f in existing}
    contradictions: list[dict] = []

    for new_fact in new_facts:
        fid = new_fact["id"]
        existing_fact = by_id.get(fid)

        if existing_fact is None:
            # Check for contradictions against locked facts of same type+service
            contradiction = _find_contradiction(new_fact, existing)
            if contradiction:
                contradictions.append({
                    "new_fact": new_fact,
                    "contradicts": contradiction,
                    "resolution": "new_fact_blocked",
                })
                logger.warning(
                    f"[established_facts] CONTRADICTION blocked: "
                    f"new='{new_fact['statement'][:80]}' vs "
                    f"locked='{contradiction['statement'][:80]}'"
                )
                # Don't add the contradicting fact — the locked one wins
                continue
            by_id[fid] = new_fact
        else:
            # Same fact ID exists
            if existing_fact.get("locked"):
                # Locked — new fact cannot override
                if new_fact.get("confidence", 0) > existing_fact.get("confidence", 0):
                    logger.info(
                        f"[established_facts] locked fact retained despite higher "
                        f"confidence new fact: {fid}"
                    )
                continue
            else:
                # Unlocked — higher confidence wins
                if new_fact.get("confidence", 0) >= existing_fact.get("confidence", 0):
                    by_id[fid] = new_fact

    merged = list(by_id.values())

    # Log contradictions for debugging
    if contradictions:
        logger.warning(
            f"[established_facts] {len(contradictions)} contradiction(s) blocked"
        )

    return merged


def get_fact_context_for_prompt(facts: list[dict]) -> str:
    """
    Format established facts for injection into LLM prompts.
    This prevents the LLM from contradicting previously proven findings.
    """
    if not facts:
        return ""

    locked = [f for f in facts if f.get("locked")]
    if not locked:
        return ""

    lines = [
        "## ESTABLISHED FACTS (from prior investigation — do NOT contradict these)",
        "",
    ]
    for f in locked:
        lines.append(
            f"- [{f['type'].upper()}] {f['statement']} "
            f"(confidence={f['confidence']:.2f}, locked=True)"
        )
    lines.append("")
    lines.append(
        "If new evidence conflicts with these facts, explicitly acknowledge "
        "the conflict and explain why the new evidence overrides the prior conclusion."
    )
    return "\n".join(lines)


def _find_contradiction(new_fact: dict, existing_facts: list[dict]) -> dict | None:
    """
    Check if a new fact contradicts any locked existing fact.

    Contradiction rules:
    - Same service + same component + type=POD_STATE: "OOMKilled" vs "0 restarts" = contradiction
    - Same service + type=ROOT_CAUSE: different root cause signals = contradiction

    Note: Different components of the same service (e.g., -compute vs -api) are
    NOT contradictions — they can genuinely have different pod states.
    """
    for existing in existing_facts:
        if not existing.get("locked"):
            continue
        if existing["service"] != new_fact["service"]:
            continue
        if existing["type"] != new_fact["type"]:
            continue

        # For POD_STATE: only contradict if same component
        if existing["type"] == POD_STATE:
            existing_component = existing.get("component", "")
            new_component = new_fact.get("component", "")
            # If both have components and they differ → not a contradiction
            if existing_component and new_component and existing_component != new_component:
                continue

            e_stmt = existing["statement"].lower()
            n_stmt = new_fact["statement"].lower()
            if ("oomkilled" in e_stmt or "oom" in e_stmt) and "0 restart" in n_stmt:
                return existing
            if "0 restart" in e_stmt and ("oomkilled" in n_stmt or "oom" in n_stmt):
                return existing
            if "running" in e_stmt and ("crash" in n_stmt or "oom" in n_stmt):
                return existing

        if existing["type"] == ROOT_CAUSE:
            # Different root cause signals for same service
            # Only contradict if they point to fundamentally different causes
            e_stmt = existing["statement"].lower()
            n_stmt = new_fact["statement"].lower()
            # OOM vs connection drop = contradiction
            has_oom_existing = "oom" in e_stmt or "memory" in e_stmt
            has_oom_new = "oom" in n_stmt or "memory" in n_stmt
            has_network_existing = "connection" in e_stmt or "network" in e_stmt
            has_network_new = "connection" in n_stmt or "network" in n_stmt
            if has_oom_existing and has_network_new and not has_oom_new:
                return existing
            if has_network_existing and has_oom_new and not has_network_new:
                return existing

    return None
