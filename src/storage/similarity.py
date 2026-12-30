from difflib import SequenceMatcher
from src.storage.rca_store import load_recent_rcas


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def build_incident_text(payload: dict) -> str:
    parts = []
    parsed = payload.get("parsed_input") or {}
    probable_root_cause = payload.get("reason", {}).get("probable_root_cause", "")
    summary = payload.get("reason", {}).get("summary", "")
    namespace = parsed.get("namespace", "")
    service = parsed.get("service", "")
    symptoms = parsed.get("symptoms", "")

    parts.extend([namespace, service, symptoms, probable_root_cause, summary])
    return " ".join(str(x) for x in parts if x)


def find_similar_incidents(current_payload: dict, limit: int = 3):
    current_text = build_incident_text(current_payload)
    previous = load_recent_rcas(limit=50)

    scored = []
    for item in previous:
        old_text = build_incident_text(item)
        score = similarity(current_text, old_text)
        scored.append({
            "score": round(score, 3),
            "incident_id": item.get("incident_id"),
            "severity": item.get("severity"),
            "root_cause": item.get("reason", {}).get("probable_root_cause"),
            "recommendations": item.get("recommendations", []),
            "timestamp": item.get("timestamp"),
        })

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:limit]
