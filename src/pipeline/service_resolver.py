"""
Service name resolver — fuzzy matches user input against known service registry.
Prevents wasted investigation on non-existent service names.
"""

import json
from pathlib import Path

_REGISTRY_FILE = Path(__file__).resolve().parent.parent.parent / "config" / "service_repos.json"


def load_known_services() -> list[str]:
    try:
        data = json.loads(_REGISTRY_FILE.read_text(encoding="utf-8"))
        return list(data.keys())
    except Exception:
        return []


def _similarity(a: str, b: str) -> float:
    """Simple token overlap similarity — no external deps needed."""
    a_tokens = set(a.lower().replace("-", " ").replace("_", " ").split())
    b_tokens = set(b.lower().replace("-", " ").replace("_", " ").split())
    if not a_tokens or not b_tokens:
        return 0.0
    intersection = a_tokens & b_tokens
    union = a_tokens | b_tokens
    return len(intersection) / len(union)


def find_similar_services(service_name: str, limit: int = 5) -> list[str]:
    """
    Returns list of known service names similar to the input.
    Empty list means exact match found or no candidates.
    """
    if not service_name or service_name == "unknown":
        return []

    known = load_known_services()

    # Exact match — no need to ask
    if service_name in known:
        return []

    # Score all known services
    scored = [
        (svc, _similarity(service_name, svc))
        for svc in known
    ]
    scored = [(svc, score) for svc, score in scored if score > 0.0]
    scored.sort(key=lambda x: x[1], reverse=True)

    return [svc for svc, _ in scored[:limit]]


def is_known_service(service_name: str) -> bool:
    return service_name in load_known_services()
