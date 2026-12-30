"""
Safe State Merge
=================
Prevents nodes from overwriting populated observability fields
with empty dict/list values.

Rule: Do NOT overwrite existing non-empty state with empty incoming values.
"""

# Fields that should never be overwritten with empty values
_PROTECTED_FIELDS = {
    "metrics",
    "trace_data",
    "timeline_events",
    "dependency_chain",
    "runtime_graph",
    "blast_radius",
    "ranked_evidence",
    "resolved_namespace",
    "active_service",
    "incident_window",
}


def safe_merge(existing_state: dict, incoming: dict) -> dict:
    """
    Merge incoming node output into existing state.
    Never overwrites populated fields with empty values.
    """
    result = dict(existing_state)

    for key, value in incoming.items():
        if key in _PROTECTED_FIELDS:
            existing = existing_state.get(key)
            # Only update if incoming has real data OR existing is empty
            if value in (None, {}, []):
                continue  # skip empty incoming
            result[key] = value
        else:
            result[key] = value

    return result


def safe_node_output(state: dict, output: dict) -> dict:
    """
    Apply safe merge rules to a node's output dict.
    Use this in final_rca and other merge-heavy nodes.
    """
    protected = {}
    for field in _PROTECTED_FIELDS:
        existing = state.get(field)
        incoming = output.get(field)
        if incoming in (None, {}, []) and existing not in (None, {}, []):
            protected[field] = existing  # preserve existing
        elif incoming not in (None, {}, []):
            protected[field] = incoming  # use incoming if it has data

    result = dict(output)
    result.update(protected)
    return result
