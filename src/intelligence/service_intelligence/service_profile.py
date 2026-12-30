"""
Service Profile
================
Canonical service context object.

ServiceProfile is the single source of truth for what the planner and pivot
know about a service before investigation starts.

Sources (in priority order):
  1. Service registry (data/service_registry.json)
  2. Dependency map (cache/service_map/dependency_map.json)
  3. Incident history (artifacts/incident_memory/history.jsonl)
  4. Failure pattern library (static, in failure_patterns.py)

The profile is built once per investigation and passed to:
  - investigation_planner.plan()   → enriches step reasons and priorities
  - replanner.replan()             → constrains pivot candidates
  - pivot.pivot()                  → limits pivot to known critical paths

Schema:
{
    "service_name":            str,
    "namespace":               str,
    "owners":                  list[str],
    "upstreams":               list[str],   # services this service calls
    "downstreams":             list[str],   # services that call this service
    "dependencies":            list[str],   # all related services (union)
    "critical_paths":          list[str],   # services on the critical path
    "known_failure_patterns":  list[str],   # e.g. ["oom_memory_leak", "deployment_rollback"]
    "golden_traces":           list[dict],  # baseline trace snapshots
    "runbooks":                list[str],   # runbook URLs
    "recent_incidents":        list[dict],  # last N incidents for this service
    "role":                    str,         # api | worker | gateway | batch | unknown
    "component_type":          str,         # from registry components map
    "has_recent_oom":          bool,        # shortcut: any OOM in recent_incidents
    "has_recent_deployment":   bool,        # shortcut: any deployment in recent_incidents
    "upstream_oom_risk":       list[str],   # upstream services with recent OOM history
}
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any


# ── Schema ────────────────────────────────────────────────────────────────────

@dataclass
class ServiceProfile:
    service_name:           str
    namespace:              str              = "production"
    owners:                 list[str]        = field(default_factory=list)
    upstreams:              list[str]        = field(default_factory=list)
    downstreams:            list[str]        = field(default_factory=list)
    dependencies:           list[str]        = field(default_factory=list)
    critical_paths:         list[str]        = field(default_factory=list)
    known_failure_patterns: list[str]        = field(default_factory=list)
    golden_traces:          list[dict]       = field(default_factory=list)
    runbooks:               list[str]        = field(default_factory=list)
    recent_incidents:       list[dict]       = field(default_factory=list)
    role:                   str              = "unknown"
    component_type:         str              = "unknown"
    has_recent_oom:         bool             = False
    has_recent_deployment:  bool             = False
    upstream_oom_risk:      list[str]        = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ServiceProfile":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def context_summary(self) -> str:
        """
        One-paragraph summary for planner step reasons.

        Example:
        "order-service (worker_compute, production): depends on catalog-api, rabbitmq.
         catalog-api has recent OOM history. Known patterns: oom_memory_leak.
         Critical path: order-service → catalog-api → postgres."
        """
        parts: list[str] = [f"{self.service_name} ({self.role}, {self.namespace})"]

        if self.upstreams:
            parts.append(f"depends on {', '.join(self.upstreams[:5])}")

        if self.upstream_oom_risk:
            parts.append(f"upstream OOM risk: {', '.join(self.upstream_oom_risk)}")

        if self.known_failure_patterns:
            parts.append(f"known patterns: {', '.join(self.known_failure_patterns[:3])}")

        if self.critical_paths:
            parts.append(f"critical path: {' → '.join(self.critical_paths[:5])}")

        if self.has_recent_oom:
            parts.append("has recent OOM history")

        if self.has_recent_deployment:
            parts.append("has recent deployment")

        return ". ".join(parts) + "."


# ── Public API ────────────────────────────────────────────────────────────────

def build_service_profile(
    service_name: str,
    namespace: str = "production",
    registry: dict | None = None,
    dependency_map: dict | None = None,
    incident_history: list[dict] | None = None,
) -> ServiceProfile:
    """
    Build a ServiceProfile from available sources.

    All sources are optional — returns a minimal profile if nothing is available.
    Never raises; degrades gracefully.
    """
    profile = ServiceProfile(service_name=service_name, namespace=namespace)

    # ── 1. Enrich from service registry ──────────────────────────────────────
    reg = registry or _load_registry()
    _enrich_from_registry(profile, reg, namespace)

    # ── 2. Enrich from dependency map ─────────────────────────────────────────
    dep_map = dependency_map or _load_dependency_map()
    _enrich_from_dependency_map(profile, dep_map)

    # ── 3. Enrich from incident history ───────────────────────────────────────
    history = incident_history or _load_incident_history()
    _enrich_from_history(profile, history)

    # ── 4. Compute derived shortcuts ──────────────────────────────────────────
    _compute_shortcuts(profile)

    return profile


def load_service_profile(
    service_name: str,
    namespace: str = "production",
) -> "ServiceProfile | None":
    """
    Load a cached ServiceProfile from disk.
    Returns None if not found.
    """
    cache_path = _profile_cache_path(service_name, namespace)
    if not cache_path.exists():
        return None
    try:
        data = json.loads(cache_path.read_text())
        return ServiceProfile.from_dict(data)
    except Exception:
        return None


def save_service_profile(profile: ServiceProfile) -> None:
    """Persist a ServiceProfile to disk cache."""
    cache_path = _profile_cache_path(profile.service_name, profile.namespace)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(profile.to_dict(), indent=2))


# ── Registry enrichment ───────────────────────────────────────────────────────

def _enrich_from_registry(profile: ServiceProfile, registry: dict, namespace: str) -> None:
    services = (registry.get(namespace) or {}).get("services") or {}
    row = services.get(profile.service_name) or {}
    if not row:
        return

    # Owners from registry metadata
    profile.owners = row.get("owners") or []

    # Role from components map
    components = row.get("components") or {}
    for comp_name, comp in components.items():
        if profile.service_name in comp_name:
            profile.role = comp.get("type") or "unknown"
            profile.component_type = comp.get("type") or "unknown"
            break

    # Runbooks
    profile.runbooks = row.get("runbooks") or []


# ── Dependency map enrichment ─────────────────────────────────────────────────

def _enrich_from_dependency_map(profile: ServiceProfile, dep_map: dict) -> None:
    edges = dep_map.get("edges") or []
    svc = profile.service_name

    upstreams: list[str] = []
    downstreams: list[str] = []

    for edge in edges:
        if edge.get("stale"):
            continue
        frm = edge.get("from") or ""
        to = edge.get("to") or ""
        weight = edge.get("weight", 1.0)

        if frm == svc and to:
            upstreams.append(to)
            # High-weight edges are on the critical path
            if weight >= 0.8:
                if to not in profile.critical_paths:
                    profile.critical_paths.append(to)

        if to == svc and frm:
            downstreams.append(frm)

    profile.upstreams = list(dict.fromkeys(upstreams))
    profile.downstreams = list(dict.fromkeys(downstreams))
    profile.dependencies = list(dict.fromkeys(upstreams + downstreams))

    # Build critical path: service → upstreams on critical path
    if profile.critical_paths:
        profile.critical_paths = [svc] + profile.critical_paths


# ── Incident history enrichment ───────────────────────────────────────────────

def _enrich_from_history(profile: ServiceProfile, history: list[dict]) -> None:
    """Populate recent_incidents and known_failure_patterns from history."""
    relevant = [
        inc for inc in history
        if _incident_involves(inc, profile.service_name)
    ]
    # Most recent first, cap at 10
    relevant.sort(key=lambda x: x.get("timestamp") or "", reverse=True)
    profile.recent_incidents = relevant[:10]

    # Extract known failure patterns from past incidents
    patterns: list[str] = []
    for inc in profile.recent_incidents:
        pattern = inc.get("root_cause_pattern") or inc.get("pattern") or ""
        if pattern and pattern not in patterns:
            patterns.append(pattern)
    profile.known_failure_patterns = patterns[:5]


def _incident_involves(incident: dict, service_name: str) -> bool:
    """Return True if the incident involves this service."""
    svc = (incident.get("service") or incident.get("root_service") or "").lower()
    return service_name.lower() in svc or svc in service_name.lower()


# ── Derived shortcuts ─────────────────────────────────────────────────────────

def _compute_shortcuts(profile: ServiceProfile) -> None:
    """Compute boolean shortcuts from recent_incidents."""
    for inc in profile.recent_incidents:
        pattern = (inc.get("root_cause_pattern") or inc.get("pattern") or "").lower()
        signal = (inc.get("root_signal") or "").lower()

        if "oom" in pattern or "oom" in signal or "memory" in pattern:
            profile.has_recent_oom = True

        if "deploy" in pattern or "deploy" in signal or "rollout" in pattern:
            profile.has_recent_deployment = True

    # Upstream OOM risk: upstreams that have OOM in their recent history
    # (populated by caller if full history is available — left empty here
    #  since we don't have cross-service history in this function)


# ── Disk I/O helpers ──────────────────────────────────────────────────────────

def _profile_cache_path(service_name: str, namespace: str) -> Path:
    safe_name = service_name.replace("/", "_").replace("\\", "_")
    return Path("cache") / "service_profiles" / namespace / f"{safe_name}.json"


def _load_registry() -> dict:
    try:
        return json.loads(Path("data/service_registry.json").read_text())
    except Exception:
        return {}


def _load_dependency_map() -> dict:
    try:
        # Read from service registry (single source of truth)
        reg_path = Path("data/service_registry.json")
        if reg_path.exists():
            registry = json.loads(reg_path.read_text(encoding="utf-8"))
            edges = []
            for ns_name, ns_data in registry.items():
                if not isinstance(ns_data, dict) or "services" not in ns_data:
                    continue
                for svc_name, svc_data in ns_data.get("services", {}).items():
                    deps = svc_data.get("dependencies", {})
                    for dep in deps.get("upstream", []):
                        edges.append({
                            "from": svc_name,
                            "to": dep.get("service", ""),
                            "call_type": dep.get("call_type", "unknown"),
                            "confidence": dep.get("confidence", 0.5),
                        })
            if edges:
                return {"edges": edges}
        return {"edges": []}
    except Exception:
        return {"edges": []}


def _load_incident_history() -> list[dict]:
    try:
        path = Path("artifacts/incident_memory/history.jsonl")
        if not path.exists():
            return []
        lines = path.read_text().strip().splitlines()
        return [json.loads(line) for line in lines if line.strip()]
    except Exception:
        return []
