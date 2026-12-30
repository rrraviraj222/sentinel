"""
Incident Intelligence Module
=============================
Reusable functions for RCA intelligence. No LLM calls, no graph mutations.
Pure utility functions that can be imported by future nodes.

Storage: artifacts/incident_memory/history.jsonl
"""

import hashlib
import json
import os
from collections import deque
from pathlib import Path

# Storage path for incident history
HISTORY_PATH = Path("artifacts/incident_memory/history.jsonl")


# 1. Historical Incident Learning

def load_incident_history() -> list[dict]:
    """Load all past incident records from JSONL file.
    Returns empty list if file missing or unreadable."""
    if not HISTORY_PATH.exists():
        return []

    records = []
    try:
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    # Skip malformed lines
                    continue
    except Exception:
        return []

    return records


def save_incident_history(record: dict) -> None:
    """Append a single incident record to history.
    Creates file and parent dirs if needed. Never raises."""
    try:
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(HISTORY_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        # Never crash the RCA flow
        pass


# 2. Incident Fingerprinting

def build_incident_fingerprint(record: dict) -> str:
    """Create a stable hash fingerprint for an incident.
    Based on service, symptoms, and root cause type.
    Useful for deduplication and similarity matching."""
    parts = [
        str(record.get("service", "")).lower().strip(),
        ",".join(sorted(
            s.lower().strip()
            for s in record.get("symptoms", [])
            if s
        )),
        str(record.get("root_cause_type", "")).lower().strip(),
    ]
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# 3. Similar Incident Search
def find_similar_incidents(
    service: str,
    symptoms: list[str],
    limit: int = 5,
) -> list[dict]:
    """Find past incidents similar to the current one.
    Matches on service name and overlapping symptoms.
    Returns top N matches sorted by similarity score."""
    history = load_incident_history()
    if not history:
        return []

    service_lower = service.lower().strip()
    symptom_set = {s.lower().strip() for s in symptoms if s}

    scored = []

    for record in history:
        score = 0.0

        # Service match
        record_service = str(record.get("service", "")).lower().strip()
        if record_service == service_lower:
            score += 0.5
        elif service_lower in record_service or record_service in service_lower:
            score += 0.2

        # Symptom overlap
        record_symptoms = {
            s.lower().strip()
            for s in record.get("symptoms", [])
            if s
        }
        if symptom_set and record_symptoms:
            overlap = len(symptom_set & record_symptoms)
            total = len(symptom_set | record_symptoms)
            if total > 0:
                score += 0.5 * (overlap / total)

        if score > 0:
            scored.append({
                "record": record,
                "similarity_score": round(score, 3),
            })

    # Sort by similarity descending
    scored.sort(key=lambda x: x["similarity_score"], reverse=True)
    return scored[:limit]


# 4. Service Dependency Map Helpers

def get_dependency_neighbors(service: str, dependency_map: dict) -> dict:
    """Get immediate upstream and downstream neighbors for a service.
    dependency_map format: {service: [downstream1, downstream2, ...]}"""
    service = service.lower().strip()

    downstreams = []
    upstreams = []

    for src, targets in dependency_map.items():
        src_lower = src.lower().strip()
        target_list = targets if isinstance(targets, list) else list(targets)
        normalized_targets = [t.lower().strip() for t in target_list]

        if src_lower == service:
            downstreams.extend(target_list)

        if service in normalized_targets:
            upstreams.append(src)

    return {
        "service": service,
        "upstreams": upstreams,
        "downstreams": downstreams,
    }


# 5. Blast Radius Helper

def calculate_simple_blast_radius(
    service: str,
    dependency_map: dict,
    max_depth: int = 3,
) -> dict:
    """BFS traversal to find all services impacted by a failure.
    Returns impacted services with their depth from the source."""
    service = service.lower().strip()
    visited = {}
    queue = deque([(service, 0)])

    while queue:
        current, depth = queue.popleft()

        if current in visited:
            continue
        if depth > max_depth:
            continue

        visited[current] = depth

        # Find downstreams of current service
        for src, targets in dependency_map.items():
            if src.lower().strip() != current:
                continue
            target_list = targets if isinstance(targets, list) else list(targets)
            for target in target_list:
                t = target.lower().strip()
                if t not in visited:
                    queue.append((t, depth + 1))

    # Remove the source service itself
    visited.pop(service, None)

    return {
        "source_service": service,
        "impacted_services": visited,
        "total_impacted": len(visited),
        "max_depth_reached": max(visited.values()) if visited else 0,
    }


# 6. Probabilistic Scoring Helper

def calculate_probabilistic_score(
    evidence: list[dict],
    dependency_hits: list[dict],
    trace_hits: list[dict],
) -> dict:
    """Calculate a simple probabilistic root cause score.
    Combines evidence confidence, dependency correlation, and trace correlation."""
    if not evidence:
        return {"score": 0.0, "confidence": "none", "breakdown": {}}

    # Evidence base score (average confidence)
    confidences = []
    for ev in evidence:
        conf = ev.get("confidence", 0.3)
        if isinstance(conf, str):
            conf = {"high": 0.9, "medium": 0.6, "low": 0.3}.get(conf, 0.3)
        confidences.append(float(conf))

    evidence_score = sum(confidences) / len(confidences) if confidences else 0.0

    # Dependency correlation score
    dep_score = min(len(dependency_hits) * 0.15, 0.4) if dependency_hits else 0.0

    # Trace correlation score
    trace_score = min(len(trace_hits) * 0.2, 0.5) if trace_hits else 0.0

    # Combined score
    total = min(evidence_score + dep_score + trace_score, 1.0)

    # Confidence label
    if total >= 0.75:
        label = "high"
    elif total >= 0.5:
        label = "medium"
    else:
        label = "low"

    return {
        "score": round(total, 3),
        "confidence": label,
        "breakdown": {
            "evidence_score": round(evidence_score, 3),
            "dependency_score": round(dep_score, 3),
            "trace_score": round(trace_score, 3),
        },
    }


# 7. Incident Memory Pattern Helper

def extract_incident_pattern(record: dict) -> dict:
    """Extract a reusable pattern from a resolved incident.
    Useful for building a knowledge base of failure modes."""
    return {
        "fingerprint": build_incident_fingerprint(record),
        "service": record.get("service", "unknown"),
        "symptoms": record.get("symptoms", []),
        "root_cause_type": record.get("root_cause_type", "unknown"),
        "root_cause_summary": record.get("root_cause_summary", ""),
        "resolution": record.get("resolution", ""),
        "time_to_resolve_minutes": record.get("time_to_resolve_minutes"),
        "recurrence_count": record.get("recurrence_count", 1),
        "tags": record.get("tags", []),
    }
