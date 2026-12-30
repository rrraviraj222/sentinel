from src.state.incident_state import IncidentState

IMPORTANT_KEYS = [
    "service_name",
    "namespace",
    "time_range",
    "trace_id",
]


def context_resolver_node(state: IncidentState) -> dict:

    parsed = state.get("parsed_input", {}) or {}
    history = state.get("chat_history", [])

    resolved = dict(parsed)

    for msg in reversed(history):
        if msg.get("role") != "user":
            continue

        content = str(msg.get("content", "")).lower()

        if "namespace" not in resolved:
            # Scan chat history for any known namespace names
            try:
                from src.graph.nodes.environment_context_node import _flatten_registry, _load_registry
                known_ns = {e["namespace"].lower() for e in _flatten_registry(_load_registry()) if e.get("namespace")}
                for ns in known_ns:
                    if ns in content:
                        resolved["namespace"] = ns
                        break
            except Exception:
                pass

        found = sum(1 for k in IMPORTANT_KEYS if k in resolved)
        if found >= 2:
            break

    return {
        "parsed_input": resolved,
    }
