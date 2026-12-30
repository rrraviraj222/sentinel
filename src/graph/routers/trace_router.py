from typing import Literal

from src.state.incident_state import IncidentState


TraceRoute=Literal[
    "trace_investigation",
    "normal_investigation",
]

def trace_router(state: IncidentState) -> TraceRoute:
    try:
        parsed = state.get("parsed_input",{})
        trace_ids = parsed.get("trace_id", [])
        if trace_ids:
            return "trace_investigation"
        return "normal_investigation"
    except OSError:
        return "normal_investigation"
