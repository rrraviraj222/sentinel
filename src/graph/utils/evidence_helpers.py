def normalize_text(text: str) -> str:
    if not isinstance(text, str):
        return ""
    return text.strip().lower()


def build_dedup_key(evidence: dict) -> tuple:
    service = (
        evidence.get("service")
        or evidence.get("service_name")
        or "unknown"
    )

    signal = (
        evidence.get("signal")
        or evidence.get("issue")
        or evidence.get("suspected_root_cause")
        or evidence.get("title")
        or ""
    )

    description = (
        evidence.get("description")
        or evidence.get("summary")
        or evidence.get("message")
        or ""
    )

    return (
        normalize_text(evidence.get("source", "")),
        normalize_text(service),
        normalize_text(signal),
        normalize_text(description)[:180],
    )


def classify_evidence_type(evidence: dict) -> str:
    signal = normalize_text(
        evidence.get("signal")
        or evidence.get("issue")
        or evidence.get("suspected_root_cause")
        or evidence.get("title")
        or ""
    )

    description = normalize_text(
        evidence.get("description")
        or evidence.get("summary")
        or evidence.get("message")
        or ""
    )

    root_keywords = [
        "oom",
        "crashloop",
        "deadlock",
        "deployment failure",
        "config mismatch",
    ]

    observability_keywords = [
        "prometheus",
        "metrics unavailable",
        "connection refused",
        "gcp sink",
        "telemetry",
        "grafana",
    ]

    symptom_keywords = [
        "probe failed",
        "timeout",
        "5xx",
        "latency",
        "restart",
    ]

    if any(k in signal or k in description for k in root_keywords):
        return "root_cause"

    if any(k in signal or k in description for k in observability_keywords):
        return "observability_gap"

    if any(k in signal or k in description for k in symptom_keywords):
        return "symptom"

    return "contributing_factor"
