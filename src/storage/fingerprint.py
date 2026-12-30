import hashlib


def build_incident_fingerprint(payload: dict) -> str:
    parsed = payload.get("parsed_input") or {}
    reason = payload.get("reason") or {}

    namespace = parsed.get("namespace", "unknown")
    service = parsed.get("service") or parsed.get("service_name") or "unknown"
    probable_root_cause = str(reason.get("probable_root_cause", "")).lower()
    severity = str(payload.get("severity", "")).lower()
    recommendations = payload.get("recommendations", [])
    recommendation_text = " ".join(str(x) for x in recommendations)

    root_text = (probable_root_cause + " " + recommendation_text).lower()

    checks = {
        "oom": ["oom", "out of memory", "memory leak"],
        "latency": ["latency", "timeout", "slow response"],
        "crashloop": ["crashloop", "restart", "backoff"],
        "grpc": ["grpc", "unavailable"],
        "prometheus": ["prometheus", "metrics unavailable"],
        "observability": ["telemetry", "logging pipeline", "monitoring"],
        "database": ["postgres", "mongodb", "database", "redis"],
        "deployment": ["deployment", "release", "rollout"],
    }

    patterns = []
    for label, keywords in checks.items():
        if any(k in root_text for k in keywords):
            patterns.append(label)

    raw = "|".join(sorted([namespace, service, severity, *patterns]))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()

    return digest[:16]
