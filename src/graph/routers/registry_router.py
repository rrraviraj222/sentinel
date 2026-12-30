from typing import Literal

from src.state.incident_state import IncidentState

RegistryRoute=Literal[
    "ready",
    "needs_service_confirmation",
    "needs_registry_fields",
]

def registry_router(state: IncidentState) -> RegistryRoute:
    try:
        candidates = state.get("service_candidates") or []
        unresolved = state.get("unresolved_service") or ""
        missing = state.get("missing_registry_fields") or {}

        if unresolved or candidates:
            return "needs_service_confirmation"
        if missing:
            return "needs_registry_fields"
        return "ready"
    except OSError:
        return "ready"
