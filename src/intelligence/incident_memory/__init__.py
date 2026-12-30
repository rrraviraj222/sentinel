"""
Incident Memory Intelligence Package
======================================
Stores and retrieves past incident records for similarity matching.

Public API:
    IncidentMemory                          — schema
    save(incident)                          — persist after RCA
    load_for_service(service, limit)        — load by service
    find_similar(service, signals, ...)     — similarity search
    score_pair(current_dict, stored)        — score two incidents
"""
from src.intelligence.incident_memory.incident_schema import IncidentMemory
from src.intelligence.incident_memory.memory_store import (
    save,
    load_all,
    load_for_service,
    load_recent,
    exists,
)
from src.intelligence.incident_memory.similarity import find_similar, score_pair

__all__ = [
    "IncidentMemory",
    "save",
    "load_all",
    "load_for_service",
    "load_recent",
    "exists",
    "find_similar",
    "score_pair",
]
