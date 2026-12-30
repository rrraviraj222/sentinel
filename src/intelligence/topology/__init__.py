"""
Topology Intelligence Package
================================
Auto-generated service topology from multiple sources.

Public API:
    build_topology(service, trace_edges, k8s_edges, ...)  -> dict
    build_topology_from_state(service, state)              -> dict
    get_topology(service)                                  -> dict
    save_edges(edges)                                      -> None
    load_all()                                             -> list[dict]
    load_for_service(service)                              -> list[dict]
    merge_edges(existing, new_edges)                       -> list[dict]
    to_dependency_map(edges)                               -> dict
"""
from src.intelligence.topology.topology_builder import (
    build_topology,
    build_topology_from_state,
    get_topology,
)
from src.intelligence.topology.topology_store import (
    save_edges,
    load_all,
    load_for_service,
    merge_edges,
    to_dependency_map,
)

__all__ = [
    "build_topology",
    "build_topology_from_state",
    "get_topology",
    "save_edges",
    "load_all",
    "load_for_service",
    "merge_edges",
    "to_dependency_map",
]
