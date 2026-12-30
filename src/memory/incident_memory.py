"""
Incident Memory + Pattern Learning
====================================
Learns recurring incidents, clusters patterns, detects repeated failures.
Uses local storage with optional embedding support.
"""

import hashlib
import json
import logging
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

MEMORY_PATH = Path("artifacts/incident_memory")
PATTERNS_FILE = MEMORY_PATH / "patterns.jsonl"
CLUSTERS_FILE = MEMORY_PATH / "clusters.json"


# ============================================================
# Pattern Learning
# ============================================================


def learn_incident_pattern(incident: dict) -> dict:
    """Extract and persist a learnable pattern from a resolved incident.

    Patterns capture:
    - service + symptom combination
    - root cause type
    - resolution approach
    - time to resolve
    """
    pattern = {
        "fingerprint": _fingerprint(incident),
        "service": incident.get("service", "unknown"),
        "namespace": incident.get("namespace", ""),
        "symptoms": incident.get("symptoms", []),
        "root_cause_type": _classify_root_cause(incident.get("root_cause", "")),
        "root_cause_summary": incident.get("root_cause", ""),
        "resolution": incident.get("resolution", ""),
        "severity": incident.get("severity", "unknown"),
        "confidence": incident.get("confidence", "low"),
        "blast_radius_severity": incident.get("blast_severity", ""),
        "recommendations": incident.get("recommendations", [])[:5],
        "learned_at": datetime.now(timezone.utc).isoformat(),
        "recurrence_count": 1,
    }

    # Check if pattern already exists and increment count
    existing = _find_existing_pattern(pattern["fingerprint"])
    if existing:
        existing["recurrence_count"] = existing.get("recurrence_count", 1) + 1
        existing["last_seen"] = pattern["learned_at"]
        _update_pattern(existing)
        logger.info(f"Updated recurring pattern: {pattern['service']} (count={existing['recurrence_count']})")
        return existing

    # Save new pattern
    _save_pattern(pattern)
    logger.info(f"Learned new pattern: {pattern['service']} [{pattern['fingerprint']}]")
    return pattern


def cluster_related_incidents(limit: int = 50) -> list[dict]:
    """Cluster incidents by service + root_cause_type.

    Returns groups of related incidents that share patterns.
    """
    patterns = _load_all_patterns()
    if not patterns:
        return []

    # Group by service + root_cause_type
    clusters = defaultdict(list)
    for p in patterns[-limit:]:
        key = f"{p.get('service', 'unknown')}::{p.get('root_cause_type', 'unknown')}"
        clusters[key].append(p)

    result = []
    for key, members in clusters.items():
        if len(members) < 1:
            continue

        service, rc_type = key.split("::", 1)
        total_recurrence = sum(m.get("recurrence_count", 1) for m in members)

        result.append({
            "cluster_key": key,
            "service": service,
            "root_cause_type": rc_type,
            "pattern_count": len(members),
            "total_recurrences": total_recurrence,
            "is_recurring": total_recurrence > 2,
            "common_symptoms": _common_symptoms(members),
            "latest": max(m.get("learned_at", "") for m in members),
        })

    return sorted(result, key=lambda x: x["total_recurrences"], reverse=True)


def retrieve_similar_incidents(
    service: str,
    symptoms: list[str],
    limit: int = 5,
) -> list[dict]:
    """Retrieve similar past incidents using symptom overlap scoring."""
    patterns = _load_all_patterns()
    if not patterns:
        return []

    service_lower = service.lower().strip()
    symptom_set = {s.lower().strip() for s in symptoms if s}

    scored = []
    for p in patterns:
        score = 0.0

        # Service match
        p_service = p.get("service", "").lower().strip()
        if p_service == service_lower:
            score += 0.5
        elif service_lower in p_service or p_service in service_lower:
            score += 0.2

        # Symptom overlap (Jaccard similarity)
        p_symptoms = {s.lower().strip() for s in p.get("symptoms", []) if s}
        if symptom_set and p_symptoms:
            intersection = len(symptom_set & p_symptoms)
            union = len(symptom_set | p_symptoms)
            if union > 0:
                score += 0.4 * (intersection / union)

        # Recurrence bonus
        recurrence = p.get("recurrence_count", 1)
        if recurrence > 1:
            score += min(recurrence * 0.05, 0.2)

        if score > 0.1:
            scored.append({
                "pattern": p,
                "similarity_score": round(score, 3),
            })

    scored.sort(key=lambda x: x["similarity_score"], reverse=True)
    return scored[:limit]


def detect_recurring_failures(service: str = None, threshold: int = 3) -> list[dict]:
    """Detect services with recurring failure patterns.

    Args:
        service: filter to specific service (None = all)
        threshold: minimum recurrence count to flag
    """
    patterns = _load_all_patterns()
    recurring = []

    for p in patterns:
        if service and p.get("service", "").lower() != service.lower():
            continue

        if p.get("recurrence_count", 1) >= threshold:
            recurring.append({
                "service": p.get("service"),
                "root_cause_type": p.get("root_cause_type"),
                "recurrence_count": p.get("recurrence_count", 1),
                "symptoms": p.get("symptoms", []),
                "last_resolution": p.get("resolution", ""),
                "fingerprint": p.get("fingerprint"),
            })

    return sorted(recurring, key=lambda x: x["recurrence_count"], reverse=True)


# ============================================================
# Self-Healing Predictions
# ============================================================


def predict_future_failures(
    service: str,
    current_symptoms: list[str],
) -> list[dict]:
    """Predict potential failures based on historical patterns.

    If current symptoms match early stages of past incidents,
    predict what might happen next.
    """
    similar = retrieve_similar_incidents(service, current_symptoms, limit=10)
    predictions = []

    for match in similar:
        pattern = match["pattern"]
        similarity = match["similarity_score"]

        if similarity < 0.3:
            continue

        predictions.append({
            "predicted_root_cause": pattern.get("root_cause_type", "unknown"),
            "predicted_severity": pattern.get("severity", "unknown"),
            "confidence": round(similarity, 3),
            "based_on_pattern": pattern.get("fingerprint", ""),
            "past_resolution": pattern.get("resolution", ""),
            "recurrence_count": pattern.get("recurrence_count", 1),
        })

    return predictions[:5]


def detect_risky_services(threshold: int = 2) -> list[dict]:
    """Detect services that are at risk of future incidents."""
    clusters = cluster_related_incidents()
    risky = []

    for cluster in clusters:
        if cluster["total_recurrences"] >= threshold:
            risky.append({
                "service": cluster["service"],
                "risk_reason": f"Recurring {cluster['root_cause_type']} failures ({cluster['total_recurrences']}x)",
                "recurrences": cluster["total_recurrences"],
                "root_cause_type": cluster["root_cause_type"],
                "common_symptoms": cluster["common_symptoms"],
            })

    return risky


def generate_preventive_actions(service: str) -> list[dict]:
    """Generate preventive actions based on historical failure patterns."""
    recurring = detect_recurring_failures(service, threshold=2)
    actions = []

    for failure in recurring:
        rc_type = failure.get("root_cause_type", "")

        if rc_type == "memory":
            actions.append({
                "action": "Increase memory limits or add HPA memory-based scaling",
                "priority": "high",
                "reason": f"Recurring OOM/memory issues ({failure['recurrence_count']}x)",
            })
        elif rc_type == "deployment":
            actions.append({
                "action": "Add canary deployment or rollback automation",
                "priority": "high",
                "reason": f"Recurring deployment failures ({failure['recurrence_count']}x)",
            })
        elif rc_type == "timeout":
            actions.append({
                "action": "Review timeout configurations and add circuit breakers",
                "priority": "medium",
                "reason": f"Recurring timeout issues ({failure['recurrence_count']}x)",
            })
        elif rc_type == "dependency":
            actions.append({
                "action": "Add retry logic and fallback mechanisms for dependencies",
                "priority": "medium",
                "reason": f"Recurring dependency failures ({failure['recurrence_count']}x)",
            })
        else:
            actions.append({
                "action": f"Investigate recurring {rc_type} pattern",
                "priority": "low",
                "reason": f"Pattern detected ({failure['recurrence_count']}x)",
            })

    return actions


# ============================================================
# Internal helpers
# ============================================================


def _fingerprint(incident: dict) -> str:
    parts = [
        str(incident.get("service", "")).lower(),
        ",".join(sorted(s.lower() for s in incident.get("symptoms", []) if s)),
        _classify_root_cause(incident.get("root_cause", "")),
    ]
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _classify_root_cause(root_cause: str) -> str:
    """Classify root cause into a category."""
    rc = root_cause.lower()
    if any(w in rc for w in ["oom", "memory", "heap"]):
        return "memory"
    if any(w in rc for w in ["timeout", "deadline", "latency"]):
        return "timeout"
    if any(w in rc for w in ["deploy", "rollout", "version"]):
        return "deployment"
    if any(w in rc for w in ["crash", "panic", "exception"]):
        return "crash"
    if any(w in rc for w in ["dependency", "upstream", "downstream"]):
        return "dependency"
    if any(w in rc for w in ["config", "env", "secret"]):
        return "configuration"
    if any(w in rc for w in ["network", "dns", "connection"]):
        return "network"
    return "unknown"


def _load_all_patterns() -> list[dict]:
    """Load all patterns from JSONL file."""
    if not PATTERNS_FILE.exists():
        return []

    patterns = []
    try:
        with open(PATTERNS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    patterns.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except Exception:
        return []

    return patterns


def _save_pattern(pattern: dict) -> None:
    """Append pattern to JSONL file."""
    try:
        MEMORY_PATH.mkdir(parents=True, exist_ok=True)
        with open(PATTERNS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(pattern, default=str) + "\n")
    except Exception as e:
        logger.warning(f"Failed to save pattern: {e}")


def _find_existing_pattern(fingerprint: str) -> dict | None:
    """Find an existing pattern by fingerprint."""
    patterns = _load_all_patterns()
    for p in patterns:
        if p.get("fingerprint") == fingerprint:
            return p
    return None


def _update_pattern(pattern: dict) -> None:
    """Update an existing pattern in the file (rewrite all)."""
    patterns = _load_all_patterns()
    updated = False

    for i, p in enumerate(patterns):
        if p.get("fingerprint") == pattern.get("fingerprint"):
            patterns[i] = pattern
            updated = True
            break

    if not updated:
        patterns.append(pattern)

    try:
        MEMORY_PATH.mkdir(parents=True, exist_ok=True)
        with open(PATTERNS_FILE, "w", encoding="utf-8") as f:
            for p in patterns:
                f.write(json.dumps(p, default=str) + "\n")
    except Exception as e:
        logger.warning(f"Failed to update pattern: {e}")


def _common_symptoms(patterns: list[dict]) -> list[str]:
    """Find most common symptoms across patterns."""
    counts = defaultdict(int)
    for p in patterns:
        for s in p.get("symptoms", []):
            counts[s.lower().strip()] += 1

    sorted_symptoms = sorted(counts.items(), key=lambda x: x[1], reverse=True)
    return [s for s, _ in sorted_symptoms[:5]]
