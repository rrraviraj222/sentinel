from pydantic import BaseModel, Field
from typing import Literal


class ParsedInput(BaseModel):
    request_type: Literal[
        "incident",
        "alert",
        "trace",
        "kubectl",
        "knowledge",
        "dependency_map",
        "followup",
        "rca_format",
    ]

    namespace: str = "unknown"
    service_name: str = "unknown"

    trace_id: list[str] = Field(default_factory=list)
    symptoms: list[str] = Field(default_factory=list)

    user_query: str

    time_range: str = "30m"
    incident_time: str = ""       # ISO 8601 start of incident
    incident_end_time: str = ""   # ISO 8601 end of incident (when user gives a range e.g. 6pm-11pm)

