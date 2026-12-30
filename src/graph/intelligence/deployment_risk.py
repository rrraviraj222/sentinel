"""
Deployment Risk Prediction
============================
Predicts whether a recent deployment caused or may cause an incident.
Pure Python — no LLM calls. Explainable scoring.
"""

from datetime import datetime, timezone

from src.common.logger import get_logger

logger = get_logger()

# File patterns that indicate risky changes
RISK_PATTERNS = {
    "config": {
        "patterns": [
            "config", ".env", ".yaml", ".yml", ".toml", ".properties",
            "settings", "application.", "values.",
        ],
        "weight": 0.7,
        "reason": "Configuration change — may alter runtime behavior",
    },
    "timeout_retry": {
        "patterns": [
            "timeout", "retry", "backoff", "circuit", "breaker",
            "deadline", "ttl", "max_attempts",
        ],
        "weight": 0.8,
        "reason": "Timeout/retry logic change — may cause cascading failures",
    },
    "auth": {
        "patterns": [
            "auth", "token", "credential", "secret", "oauth",
            "jwt", "permission", "rbac", "policy",
        ],
        "weight": 0.75,
        "reason": "Authentication/authorization change — may cause access failures",
    },
    "database": {
        "patterns": [
            "migration", "schema", "sql", "database", "db.",
            "query", "index", "table", "column",
        ],
        "weight": 0.8,
        "reason": "Database change — may cause data access failures",
    },
    "queue": {
        "patterns": [
            "queue", "kafka", "pubsub", "rabbit", "consumer",
            "producer", "topic", "subscription",
        ],
        "weight": 0.65,
        "reason": "Queue/messaging change — may cause async processing failures",
    },
    "dependency": {
        "patterns": [
            "requirements", "package.json", "go.mod", "pom.xml",
            "build.gradle", "Gemfile", "Cargo.toml", "poetry.lock",
        ],
        "weight": 0.6,
        "reason": "Dependency change — may introduce incompatible versions",
    },
    "probe": {
        "patterns": [
            "health", "probe", "readiness", "liveness", "startup",
            "healthcheck", "/healthz", "/ready",
        ],
        "weight": 0.85,
        "reason": "Health probe change — may cause false restarts or missed failures",
    },
    "memory_cpu": {
        "patterns": [
            "memory", "cpu", "resource", "limit", "request",
            "heap", "gc", "jvm", "buffer",
        ],
        "weight": 0.7,
        "reason": "Resource limit change — may cause OOM or throttling",
    },
    "networking": {
        "patterns": [
            "ingress", "service.yaml", "port", "endpoint",
            "dns", "host", "grpc", "http",
        ],
        "weight": 0.7,
        "reason": "Networking change — may cause connectivity failures",
    },
    "deployment_config": {
        "patterns": [
            "deployment.yaml", "statefulset", "daemonset",
            "hpa", "replicas", "strategy", "rollout",
        ],
        "weight": 0.75,
        "reason": "Deployment configuration change — may cause rollout issues",
    },
}


def analyze_deployment_risk(
    code_findings: dict = None,
    deployment_timestamp: str = "",
    incident_timestamp: str = "",
    historical_matches: list = None,
    runtime_dep_graph: dict = None,
    trace_edges: list = None,
    critical_services: list = None,
    blast_radius: dict = None,
    service: str = "unknown",
) -> dict:
    """Calculate deployment risk score and identify risky changes.

    Returns:
        {
            "deployment_risk_score": 0.0-1.0,
            "risk_level": "critical/high/medium/low/none",
            "risky_files": [...],
            "risk_reasons": [...],
            "suspected_deployment": bool,
            "rollback_recommendation": bool,
            "temporal_correlation": float,
            "breakdown": {...},
        }
    """
    if not code_findings:
        return _no_deployment_data()

    # Extract changed files and MR data
    changed_files = _extract_changed_files(code_findings)
    mr_diffs = code_findings.get("mr_diffs", []) or []
    recent_mrs = code_findings.get("recent_mrs", []) or []
    risk_signals = code_findings.get("risk_signals", []) or []

    # 1. File risk scoring

    file_risk, risky_files, risk_reasons = _score_file_risk(changed_files, mr_diffs)

    # 2. Temporal correlation

    temporal_score = _score_temporal_correlation(
        deployment_timestamp, incident_timestamp, recent_mrs
    )

    # 3. Historical correlation
    historical_score = _score_historical_correlation(
        service, risk_reasons, historical_matches or []
    )

    # 4. Blast radius amplification  
    blast_score = _score_blast_amplification(
        service, blast_radius or {}, critical_services or []
    )

    # 5. Dependency impact

    dep_score = _score_dependency_impact(
        service, runtime_dep_graph or {}, trace_edges or []
    )

    # 6. Aggregate
    

    weights = {
        "file_risk": 0.30,
        "temporal": 0.25,
        "historical": 0.15,
        "blast": 0.15,
        "dependency": 0.15,
    }

    scores = {
        "file_risk": file_risk,
        "temporal": temporal_score,
        "historical": historical_score,
        "blast": blast_score,
        "dependency": dep_score,
    }

    total = sum(scores[k] * weights[k] for k in weights)
    total = min(1.0, total)

    # Risk level
    if total >= 0.75:
        risk_level = "critical"
    elif total >= 0.55:
        risk_level = "high"
    elif total >= 0.35:
        risk_level = "medium"
    elif total >= 0.15:
        risk_level = "low"
    else:
        risk_level = "none"

    # Rollback recommendation
    rollback = total >= 0.6 and temporal_score >= 0.5

    # Suspected deployment
    suspected = total >= 0.4 and temporal_score >= 0.3

    logger.info(
        f"Deployment risk: {total:.3f} ({risk_level}), "
        f"risky_files={len(risky_files)}, "
        f"suspected={suspected}, rollback={rollback}"
    )

    return {
        "deployment_risk_score": round(total, 3),
        "risk_level": risk_level,
        "risky_files": risky_files,
        "risk_reasons": risk_reasons,
        "suspected_deployment": suspected,
        "rollback_recommendation": rollback,
        "temporal_correlation": round(temporal_score, 3),
        "breakdown": {k: round(v, 3) for k, v in scores.items()},
    }


# Scoring Functions


def _score_file_risk(changed_files: list[str], mr_diffs: list[dict]) -> tuple[float, list[dict], list[str]]:
    """Score risk based on changed file patterns."""
    risky_files = []
    risk_reasons = set()
    max_weight = 0.0

    # Check file names
    for filepath in changed_files:
        filepath_lower = filepath.lower()
        for category, config in RISK_PATTERNS.items():
            if any(p in filepath_lower for p in config["patterns"]):
                risky_files.append({
                    "file": filepath,
                    "category": category,
                    "weight": config["weight"],
                    "reason": config["reason"],
                })
                risk_reasons.add(config["reason"])
                max_weight = max(max_weight, config["weight"])
                break

    # Check diff content for risky patterns
    for diff in mr_diffs:
        diff_text = str(diff.get("diff", "")).lower()
        for category, config in RISK_PATTERNS.items():
            if any(p in diff_text for p in config["patterns"]):
                risk_reasons.add(config["reason"])
                max_weight = max(max_weight, config["weight"])

    # Score: combination of max risk weight and number of risky files
    if not risky_files:
        return 0.1, [], list(risk_reasons)

    count_factor = min(len(risky_files) / 5, 1.0)
    score = max_weight * 0.7 + count_factor * 0.3

    return round(score, 3), risky_files, list(risk_reasons)


def _score_temporal_correlation(
    deploy_ts: str, incident_ts: str, recent_mrs: list
) -> float:
    """Score based on time between deployment and incident."""
    deploy_time = _parse_ts(deploy_ts)
    incident_time = _parse_ts(incident_ts)

    # Try to get deploy time from recent MRs if not provided
    if not deploy_time and recent_mrs:
        for mr in recent_mrs:
            if isinstance(mr, dict):
                merged_at = mr.get("merged_at") or mr.get("timestamp", "")
                deploy_time = _parse_ts(merged_at)
                if deploy_time:
                    break

    if not deploy_time or not incident_time:
        # If we have recent MRs but no timestamps, assume moderate correlation
        return 0.4 if recent_mrs else 0.1

    delta_minutes = abs((incident_time - deploy_time).total_seconds()) / 60

    # Deployment within 10 min of incident = very high correlation
    if delta_minutes <= 10:
        return 1.0
    elif delta_minutes <= 30:
        return 0.85
    elif delta_minutes <= 60:
        return 0.7
    elif delta_minutes <= 180:
        return 0.5
    elif delta_minutes <= 720:  # 12 hours
        return 0.3
    elif delta_minutes <= 1440:  # 24 hours
        return 0.15

    return 0.05


def _score_historical_correlation(
    service: str, risk_reasons: list[str], historical: list
) -> float:
    """Score based on whether similar deployments caused past incidents."""
    if not historical:
        return 0.2

    matching = 0
    for match in historical:
        record = match.get("record") or match.get("pattern", match)
        past_rc = str(record.get("root_cause", "") or record.get("root_cause_summary", "")).lower()

        # Check if past root cause matches current risk patterns
        if any(r.lower().split("—")[0].strip() in past_rc for r in risk_reasons):
            matching += 1

        # Check if past incident was deployment-related
        if "deploy" in past_rc or "rollout" in past_rc or "version" in past_rc:
            matching += 1

    if matching >= 3:
        return 0.9
    elif matching >= 2:
        return 0.7
    elif matching >= 1:
        return 0.5

    return 0.2


def _score_blast_amplification(
    service: str, blast: dict, critical_services: list
) -> float:
    """Score based on how much damage this deployment could cause."""
    score = 0.0

    # Is this service critical?
    for cs in critical_services:
        if isinstance(cs, dict) and cs.get("service", "").lower() == service.lower():
            score += 0.5
            break

    # Blast radius severity
    if isinstance(blast, dict):
        severity = blast.get("severity", "low")
        severity_scores = {"critical": 0.5, "high": 0.4, "medium": 0.2, "low": 0.1}
        score += severity_scores.get(severity, 0.0)

    return min(score, 1.0)


def _score_dependency_impact(
    service: str, dep_graph: dict, trace_edges: list
) -> float:
    """Score based on how many services depend on this one."""
    # Count services that call this service (in-degree from traces)
    callers = set()
    for edge in trace_edges:
        if edge.get("target") == service:
            callers.add(edge.get("source", ""))

    # Count from dep graph
    if isinstance(dep_graph, dict):
        for svc, data in dep_graph.items():
            if isinstance(data, dict):
                downstreams = data.get("downstreams", {})
                if service in downstreams:
                    callers.add(svc)

    callers.discard("")

    if len(callers) >= 5:
        return 0.9
    elif len(callers) >= 3:
        return 0.7
    elif len(callers) >= 1:
        return 0.4

    return 0.1


# Helpers

def _extract_changed_files(code_findings: dict) -> list[str]:
    """Extract list of changed file paths from code findings."""
    files = []

    # From MR diffs
    for diff in code_findings.get("mr_diffs", []) or []:
        if isinstance(diff, dict):
            # Try common diff formats
            file_path = (
                diff.get("new_path")
                or diff.get("old_path")
                or diff.get("file")
                or diff.get("filename", "")
            )
            if file_path:
                files.append(file_path)

    # From service structure
    structure = code_findings.get("service_structure", "")
    if isinstance(structure, str):
        for line in structure.split("\n"):
            line = line.strip()
            if line and ("." in line) and not line.startswith("#"):
                files.append(line)

    return files


def _parse_ts(value: str) -> datetime | None:
    """Parse timestamp string to datetime."""
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    except Exception:
        return None


def _no_deployment_data() -> dict:
    """Return when no deployment data is available."""
    return {
        "deployment_risk_score": 0.0,
        "risk_level": "none",
        "risky_files": [],
        "risk_reasons": ["No deployment data available"],
        "suspected_deployment": False,
        "rollback_recommendation": False,
        "temporal_correlation": 0.0,
        "breakdown": {},
    }
