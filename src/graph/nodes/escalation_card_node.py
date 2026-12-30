"""
Escalation Card Node
======================
Shows a human-readable escalation recommendation card.
Waits for user to approve or dismiss before running full investigation.

Critical severity bypasses approval and auto-escalates.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()

# Queries that should NEVER auto-escalate regardless of signals
_NO_ESCALATE_INTENTS = frozenset({
    "pod status", "pod state", "describe pod", "describe service",
    "deployment status", "show deployment", "list pods",
    "metrics lookup", "show metrics", "cpu usage", "memory usage",
    "logs query", "show logs", "get logs", "fetch logs",
    "show dependencies", "list dependencies",
})

# Signals that warrant escalation recommendation
_ESCALATION_TRIGGERS = [
    ("oomkilled",                    "OOMKill detected"),
    ("restart spike",                "repeated pod restarts"),
    ("pod restarted",                "pod restart detected"),
    ("5xx",                          "HTTP 5xx spike"),
    ("grpc timeout",                 "gRPC timeout burst"),
    ("grpc unavailable",             "gRPC unavailable errors"),
    ("statuscode=internal",          "gRPC internal error burst"),
    ("serialization",                "DB serialization failures"),
    ("dbupdateconcurrency",          "DB concurrency errors"),
    ("cpu spike",                    "CPU anomaly detected"),
    ("cpu saturation",               "CPU saturation detected"),
    ("r-fault",                      "message queue fault"),
    ("dead-letter",                  "dead-letter queue accumulation"),
    ("dependency failure",           "dependency failure detected"),
    ("multi-service",                "multi-service degradation"),
    ("trace failure",                "distributed trace failures"),
    ("latency spike",                "sustained latency anomaly"),
    ("tail latency",                 "tail latency degradation"),
]


@safe_node("escalation_card", fallback={"escalation_card_shown": False})
def escalation_card_node(state: IncidentState) -> dict:
    service = (state.get("parsed_input") or {}).get("service_name", "unknown")
    severity = state.get("direct_answer_sources", [{}])[0].get("severity", "info") if state.get("direct_answer_sources") else "info"
    escalation_state = state.get("direct_escalation_state", "NO_ESCALATION")
    raw_reason = state.get("direct_escalation_reason", "")

    # Check if the original query is a no-escalate intent
    raw_query = (state.get("raw_input") or "").lower().strip()
    if any(intent in raw_query for intent in _NO_ESCALATE_INTENTS):
        logger.info(f"[ESCALATION CARD] suppressed — query matches no-escalate intent: '{raw_query[:60]}'")
        return {
            "escalation_recommended": False,
            "escalation_card_shown": False,
            "user_approved_investigation": False,
        }

    # Build trigger list from findings
    import json
    findings_text = json.dumps(state.get("gcp_findings") or state.get("k8s_findings") or {}, default=str).lower()
    triggers_found = [label for signal, label in _ESCALATION_TRIGGERS if signal in findings_text]

    # Add the LLM reason if not already covered
    if raw_reason and raw_reason not in " ".join(triggers_found):
        triggers_found.insert(0, raw_reason)

    triggers_found = triggers_found[:5]  # cap at 5 reasons

    # Determine confidence
    if severity in ("critical", "high") or len(triggers_found) >= 3:
        confidence = "high"
    elif len(triggers_found) >= 2:
        confidence = "medium"
    else:
        confidence = "low"

    # Critical severity auto-escalates without asking
    if severity == "critical" or escalation_state == "AUTO_ESCALATED" and severity == "high":
        logger.info(f"[ESCALATION CARD] AUTO-ESCALATING severity={severity} service={service}")
        markdown = _format_auto_escalation(service, severity, triggers_found)
        return {
            "escalation_recommended": True,
            "escalation_reason": triggers_found,
            "escalation_confidence": confidence,
            "escalation_card_shown": True,
            "user_approved_investigation": True,  # auto-approved
            "final_markdown": markdown,
        }

    # Show recommendation card and wait for user
    logger.info(f"[ESCALATION CARD] showing recommendation service={service} confidence={confidence} triggers={triggers_found}")
    markdown = _format_card(service, triggers_found, confidence)

    return {
        "escalation_recommended": True,
        "escalation_reason": triggers_found,
        "escalation_confidence": confidence,
        "escalation_card_shown": True,
        "user_approved_investigation": False,  # waiting for user
        "final_markdown": markdown,
    }


def _format_card(service: str, triggers: list[str], confidence: str) -> str:
    conf_icon = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(confidence, "⚪")
    lines = [
        f"## 🔍 Investigation Recommended — `{service}`\n",
        f"**Confidence:** {conf_icon} {confidence.upper()}\n",
        "**Signals detected:**\n",
    ]
    for t in triggers:
        lines.append(f"- {t}")
    lines += [
        "",
        "Running a full investigation will query GCP logs, Kubernetes, GitLab, and the knowledge graph.",
        "",
        "> Reply **yes** or **investigate** to run full investigation.",
        "> Reply **no** or **dismiss** to skip.",
    ]
    return "\n".join(lines)


def _format_auto_escalation(service: str, severity: str, triggers: list[str]) -> str:
    lines = [
        f"## ⚠️ Auto-Escalating — `{service}` (severity: {severity.upper()})\n",
        "**Signals detected:**\n",
    ]
    for t in triggers:
        lines.append(f"- {t}")
    lines += ["", "> Severity is critical — running full investigation automatically."]
    return "\n".join(lines)
