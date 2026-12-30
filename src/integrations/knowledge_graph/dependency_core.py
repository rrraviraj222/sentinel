from __future__ import annotations

import hashlib
import json
from collections import deque, defaultdict, Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any


MAP_PATH = Path("cache/service_map/dependency_map.json")
MAP_PATH.parent.mkdir(parents=True, exist_ok=True)

_REGISTRY_PATH = Path("data/service_registry.json")


def _sync_edges_to_registry(dep_map: dict) -> None:
    """Sync dependency edges to service registry so pivot/UI read from one place."""
    try:
        if not _REGISTRY_PATH.exists():
            return
        
        registry = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
        edges = dep_map.get("edges", [])
        
        # Build a lookup: all known service names in registry (canonical + gcp names)
        # Maps any known name variant → (namespace_key, canonical_name)
        name_to_canonical: dict[str, tuple[str, str]] = {}
        for ns_name, ns_data in registry.items():
            if not isinstance(ns_data, dict) or "services" not in ns_data:
                continue
            for svc_name, svc_data in ns_data.get("services", {}).items():
                # Canonical name
                name_to_canonical[svc_name] = (ns_name, svc_name)
                # GCP names (e.g. "scheduler-production")
                for gcp_name in svc_data.get("gcp", []):
                    name_to_canonical[gcp_name] = (ns_name, svc_name)
                # K8s name
                k8s = svc_data.get("k8s_and_prometheus", "")
                if k8s:
                    name_to_canonical[k8s] = (ns_name, svc_name)
        
        def _resolve_name(raw_name: str) -> str | None:
            """Resolve a dependency map name to a registry canonical name."""
            # Exact match
            if raw_name in name_to_canonical:
                return name_to_canonical[raw_name][1]
            # Strip namespace suffix (e.g. scheduler-staging → scheduler)
            for suffix in ("-staging", "-production", ".staging", ".production", "-rc", "-prod"):
                stripped = raw_name.replace(suffix, "")
                if stripped in name_to_canonical:
                    return name_to_canonical[stripped][1]
            # Prefix match (e.g. "portfolio-planning-api-staging" → "portfolio-planning-api")
            for known_name in name_to_canonical:
                if raw_name.startswith(known_name) and len(raw_name) - len(known_name) < 10:
                    return name_to_canonical[known_name][1]
            return None
        
        # Build per-service upstream/downstream from edges
        upstream_map: dict[str, list] = defaultdict(list)
        downstream_map: dict[str, list] = defaultdict(list)
        
        for edge in edges:
            if edge.get("stale"):
                continue
            source_raw = edge.get("from", "")
            target_raw = edge.get("to", "")
            if not source_raw or not target_raw:
                continue
            
            source = _resolve_name(source_raw) or source_raw
            target = _resolve_name(target_raw) or target_raw
            
            upstream_map[source].append({
                "service": target,
                "call_type": edge.get("call_type") or edge.get("protocol", "unknown"),
                "endpoints": [edge["endpoint"]] if edge.get("endpoint") else [],
                "confidence": edge.get("confidence", 0.5),
            })
            downstream_map[target].append({
                "service": source,
                "call_type": edge.get("call_type") or edge.get("protocol", "unknown"),
                "endpoints": [edge["endpoint"]] if edge.get("endpoint") else [],
            })
        
        # Write to registry services
        changed = False
        for ns_name, ns_data in registry.items():
            if not isinstance(ns_data, dict) or "services" not in ns_data:
                continue
            for svc_name, svc_data in ns_data.get("services", {}).items():
                upstream = upstream_map.get(svc_name, [])
                downstream = downstream_map.get(svc_name, [])
                if upstream or downstream:
                    svc_data["dependencies"] = {
                        "upstream": upstream,
                        "downstream": downstream,
                    }
                    changed = True
        
        if changed:
            _REGISTRY_PATH.write_text(json.dumps(registry, indent=2, ensure_ascii=False), encoding="utf-8")
            # Persist to S3 in background
            try:
                import threading
                from src.pipeline.registry_s3 import upload_registry
                threading.Thread(target=upload_registry, daemon=True).start()
            except Exception:
                pass
    except Exception:
        pass  # Non-critical — registry sync failure shouldn't break graph operations


CONFIDENCE_WEIGHTS = {
    "integration_test": 0.30,
    "runtime_trace":    0.35,
    "code_scan":        0.25,
    "mr_validation":    0.10,
}

STALE_AFTER_DAYS = 36


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None


def load_dependency_map() -> dict:
    if MAP_PATH.exists():
        try:
            text = MAP_PATH.read_text(encoding="utf-8").strip()
            if text:
                return json.loads(text)
        except Exception:
            pass

    return {
        "services":        {},
        "edges":           [],
        "_schema_version": 2,
        "_created_at":     now_iso(),
        "_updated_at":     now_iso(),
    }


def save_dependency_map(dep_map: dict) -> None:
    dep_map["_schema_version"] = 2
    dep_map["_updated_at"] = now_iso()
    MAP_PATH.write_text(json.dumps(dep_map, indent=2), encoding="utf-8")
    # Sync edges to service registry (single source of truth for reads)
    _sync_edges_to_registry(dep_map)


def normalize_edge_key(source_service: str, target_service: str, endpoint: str = "") -> tuple[str, str, str]:
    return (
        source_service.strip(),
        target_service.strip(),
        endpoint.strip(),
    )


def compute_confidence(edge: dict) -> float:
    sources = edge.get("sources", {})
    score = 0.0

    for source, weight in CONFIDENCE_WEIGHTS.items():
        if sources.get(source):
            score += weight

    observations = int(edge.get("observations", 0))
    if observations >= 10:
        score += 0.15
    elif observations >= 5:
        score += 0.10
    elif observations >= 2:
        score += 0.05

    if edge.get("last_seen"):
        last_seen = parse_iso(edge.get("last_seen"))
        if last_seen:
            age_days = (datetime.now(timezone.utc) - last_seen).days
            if age_days <= 7:
                score += 0.10
            elif age_days <= 30:
                score += 0.05
            elif age_days > STALE_AFTER_DAYS:
                score -= 0.20

    score += min(edge.get("runtime_observations", 0) * 0.02, 0.30)

    return round(max(0.0, min(score, 1.0)), 2)


def confidence_label(score: float) -> str:
    if score >= 0.80:
        return "high"
    if score >= 0.50:
        return "medium"
    if score >= 0.25:
        return "low"
    return "very_low"


def is_edge_stale(edge: dict) -> bool:
    last_seen = parse_iso(edge.get("last_seen"))
    if not last_seen:
        return False
    return datetime.now(timezone.utc) - last_seen > timedelta(days=STALE_AFTER_DAYS)


def ensure_service(dep_map: dict, service_name: str) -> None:
    if not service_name:
        return
    dep_map.setdefault("services", {})
    dep_map["services"].setdefault(service_name, {"dependencies": []})


def find_edge(dep_map: dict, source_service: str, target_service: str, endpoint: str = "") -> dict | None:
    key = normalize_edge_key(source_service, target_service, endpoint)

    for edge in dep_map.get("edges", []):
        current_key = normalize_edge_key(
            edge.get("from", ""),
            edge.get("to", ""),
            edge.get("endpoint", ""),
        )
        if current_key == key:
            return edge

    return None


def upsert_dependency_edge(
    source_service: str,
    target_service: str,
    endpoint: str = "",
    method: str = "",
    protocol: str = "unknown",
    source_type: str = "runtime_trace",
    trace_id: str = "",
    metadata: dict | None = None,
) -> dict:
    dep_map = load_dependency_map()

    ensure_service(dep_map, source_service)
    ensure_service(dep_map, target_service)

    edge = find_edge(dep_map, source_service, target_service, endpoint)

    if edge is None:
        edge = {
            "from":               source_service,
            "to":                 target_service,
            "endpoint":           endpoint,
            "method":             method,
            "protocol":           protocol,
            "call_type":          protocol,
            "sources":            {},
            "observations":       0,
            "first_seen":         now_iso(),
            "last_seen":          now_iso(),
            "last_seen_trace_id":      "",
            "previous_seen_trace_id": "",
            "last_validated_at":  "",
            "stale":              False,
            "confidence":         0.0,
            "confidence_label":   "very_low",
            "metadata":           {},
        }
        dep_map.setdefault("edges", []).append(edge)

    edge["method"]    = method or edge.get("method", "")
    edge["protocol"]  = protocol or edge.get("protocol", "unknown")
    edge["call_type"] = edge["protocol"]
    edge["last_seen"] = now_iso()
    edge["observations"] = int(edge.get("observations", 0)) + 1

    if source_type == "runtime_trace":
        edge["runtime_observations"] = int(edge.get("runtime_observations", 0)) + 1
        edge["last_seen_runtime"] = now_iso()

    edge.setdefault("sources", {})
    edge["sources"][source_type] = True

    # Bounded trace proof — replaces old unbounded trace_ids list
    update_edge_trace_proof(edge, trace_id)

    if metadata:
        edge.setdefault("metadata", {})
        edge["metadata"].update(metadata)

    edge["stale"]            = is_edge_stale(edge)
    edge["confidence"]       = compute_confidence(edge)
    edge["confidence_label"] = confidence_label(edge["confidence"])

    sync_edge_to_service_dependencies(dep_map, edge)
    save_dependency_map(dep_map)
    return edge


def sync_edge_to_service_dependencies(dep_map: dict, edge: dict) -> None:
    source   = edge.get("from", "")
    target   = edge.get("to", "")
    endpoint = edge.get("endpoint", "")

    if not source or not target:
        return

    ensure_service(dep_map, source)
    ensure_service(dep_map, target)

    deps = dep_map["services"][source].setdefault("dependencies", [])

    existing = None
    for dep in deps:
        if dep.get("target_service") == target:
            existing = dep
            break

    if existing is None:
        existing = {
            "target_service":   target,
            "call_type":        edge.get("protocol", "unknown"),
            "endpoints":        [],
            "confidence":       edge.get("confidence", 0.0),
            "confidence_label": edge.get("confidence_label", "very_low"),
            "last_seen":        edge.get("last_seen", ""),
        }
        deps.append(existing)

    if endpoint:
        existing.setdefault("endpoints", [])
        if endpoint not in existing["endpoints"]:
            existing["endpoints"].append(endpoint)

    existing["call_type"]        = edge.get("protocol", existing.get("call_type", "unknown"))
    existing["confidence"]       = edge.get("confidence", 0.0)
    existing["confidence_label"] = edge.get("confidence_label", "very_low")
    existing["last_seen"]        = edge.get("last_seen", "")


def update_edge_trace_proof(edge: dict, trace_id: str) -> None:
    """Keep only last two trace IDs as bounded proof — no unbounded list growth."""
    if not trace_id:
        return
    current_last = edge.get("last_seen_trace_id")
    if current_last == trace_id:
        return
    edge["previous_seen_trace_id"] = current_last
    edge["last_seen_trace_id"] = trace_id


def mark_edge_source(edge: dict, source_name: str) -> None:
    edge.setdefault("sources", {})[source_name] = True


def recompute_total_observations(edge: dict) -> None:
    edge["total_observations"] = (
        int(edge.get("runtime_observations", 0))
        + int(edge.get("bootstrap_observations", 0))
    )


def learn_from_runtime_trace(
    source_service: str,
    target_service: str,
    endpoint: str = "",
    method: str = "",
    protocol: str = "unknown",
    trace_id: str = "",
    learning_source: str = "runtime_trace",
) -> dict:
    dep_map = load_dependency_map()
    ensure_service(dep_map, source_service)
    ensure_service(dep_map, target_service)

    edge = find_edge(dep_map, source_service, target_service, endpoint)
    if edge is None:
        edge = {
            "from":                    source_service,
            "to":                      target_service,
            "endpoint":                endpoint,
            "method":                  method,
            "protocol":                protocol,
            "call_type":               protocol,
            "sources":                 {},
            "observations":            0,
            "runtime_observations":    0,
            "bootstrap_observations":  0,
            "total_observations":      0,
            "first_seen_at":           now_iso(),
            "last_seen_at":            now_iso(),
            "last_seen_trace_id":      "",
            "previous_seen_trace_id": "",
            "last_validated_at":       "",
            "stale":                   False,
            "stale_days":              0,
            "confidence":              0.35,
            "confidence_label":        "very_low",
            "runtime_confidence_boost": 0.0,
            "metadata":                {},
        }
        dep_map.setdefault("edges", []).append(edge)

    # Update endpoint/protocol if we now have better data
    if endpoint and not edge.get("endpoint"):
        edge["endpoint"] = endpoint
    if method and not edge.get("method"):
        edge["method"] = method
    if protocol != "unknown" and edge.get("protocol") in ("", "unknown"):
        edge["protocol"] = protocol
        edge["call_type"] = protocol

    # Source-specific observation counts
    if learning_source == "historical_bootstrap":
        edge["bootstrap_observations"] = int(edge.get("bootstrap_observations", 0)) + 1
        mark_edge_source(edge, "historical_bootstrap")
    else:
        edge["runtime_observations"] = int(edge.get("runtime_observations", 0)) + 1
        mark_edge_source(edge, "runtime_trace")

    edge["observations"] = int(edge.get("observations", 0)) + 1
    recompute_total_observations(edge)

    # Bounded trace proof — only last two trace IDs kept
    update_edge_trace_proof(edge, trace_id)

    # Timestamps
    now = now_iso()
    if not edge.get("first_seen_at"):
        edge["first_seen_at"] = now
    edge["last_seen_at"] = now
    edge["last_seen"] = now  # keep for backward compat with existing code

    if learning_source != "historical_bootstrap":
        edge["last_seen_runtime"] = now

    # Learning source metadata
    edge.setdefault("metadata", {})["last_learning_source"] = learning_source

    # Confidence boost — runtime observations weighted higher than bootstrap
    runtime_obs   = int(edge.get("runtime_observations", 0))
    bootstrap_obs = int(edge.get("bootstrap_observations", 0))
    weighted_obs  = runtime_obs + bootstrap_obs * 0.35
    observation_boost = min(weighted_obs * 0.02, 0.30)
    edge["runtime_confidence_boost"] = round(observation_boost, 3)
    edge["confidence"] = round(min(
        compute_confidence(edge) + observation_boost,
        0.99,
    ), 2)
    edge["confidence_label"] = confidence_label(edge["confidence"])

    # Stale reset
    edge["stale"]      = False
    edge["stale_days"] = 0

    sync_edge_to_service_dependencies(dep_map, edge)
    save_dependency_map(dep_map)
    return edge


def mark_mr_validated(
    source_service: str,
    target_service: str,
    endpoint: str = "",
    mr_url: str = "",
    commit_sha: str = "",
) -> dict | None:
    dep_map = load_dependency_map()
    edge = find_edge(dep_map, source_service, target_service, endpoint)

    if not edge:
        return None

    edge.setdefault("sources", {})
    edge["sources"]["mr_validation"] = True
    edge["last_validated_at"] = now_iso()
    edge.setdefault("metadata", {})
    edge["metadata"]["mr_url"]      = mr_url
    edge["metadata"]["commit_sha"]  = commit_sha
    edge["confidence"]       = compute_confidence(edge)
    edge["confidence_label"] = confidence_label(edge["confidence"])

    sync_edge_to_service_dependencies(dep_map, edge)
    save_dependency_map(dep_map)
    return edge


def refresh_stale_edges() -> dict:
    dep_map = load_dependency_map()

    stale_count  = 0
    active_count = 0

    for edge in dep_map.get("edges", []):
        last_seen = parse_iso(edge.get("last_seen"))
        if not last_seen:
            continue

        age_days = (datetime.now(timezone.utc) - last_seen).days

        if age_days > STALE_AFTER_DAYS:
            edge["stale"] = True
            # Confidence decay on stale edges
            edge["confidence"] = round(max(0.10, edge.get("confidence", 0.5) * 0.50), 2)
            edge["confidence_label"] = confidence_label(edge["confidence"])
            stale_count += 1
        else:
            edge["stale"] = False
            active_count += 1

        sync_edge_to_service_dependencies(dep_map, edge)

    save_dependency_map(dep_map)

    return {
        "active_edges": active_count,
        "stale_edges":  stale_count,
        "total_edges":  active_count + stale_count,
    }


def validate_edge_against_runtime(
    source_service: str,
    target_service: str,
) -> bool:
    """Mark an edge as runtime-validated, boosting its confidence."""
    dep_map = load_dependency_map()
    changed = False

    for edge in dep_map.get("edges", []):
        if edge.get("from") == source_service and edge.get("to") == target_service:
            edge["validated_runtime"] = now_iso()
            edge["confidence"]        = round(min(1.0, edge.get("confidence", 0.5) + 0.05), 2)
            edge["confidence_label"]  = confidence_label(edge["confidence"])
            edge["stale"]             = False
            changed = True

    if changed:
        save_dependency_map(dep_map)

    return changed


def attach_service_version(
    service_name: str,
    commit_sha: str,
) -> bool:
    """Record a new deployment commit for a service and decay outgoing edge confidence."""
    dep_map = load_dependency_map()

    dep_map.setdefault("service_versions", {})
    existing = dep_map["service_versions"].get(service_name, {})

    if existing.get("commit_sha") == commit_sha:
        return False

    dep_map["service_versions"][service_name] = {
        "commit_sha": commit_sha,
        "updated_at": now_iso(),
    }

    # Decay confidence on all outgoing edges — deployment may have changed behaviour
    for edge in dep_map.get("edges", []):
        if edge.get("from") != service_name:
            continue
        edge["confidence"]       = round(max(0.20, edge.get("confidence", 0.5) * 0.80), 2)
        edge["confidence_label"] = confidence_label(edge["confidence"])

    save_dependency_map(dep_map)
    return True


def calculate_blast_radius_score(service_name: str, max_depth: int = 4) -> dict:
    dep_map = load_dependency_map()

    graph: dict[str, list] = defaultdict(list)
    for edge in dep_map.get("edges", []):
        if not edge.get("stale"):
            graph[edge["from"]].append(edge)

    visited:           set   = set()
    queue                    = deque([(service_name, 0)])
    impacted_services: set   = set()
    impacted_edges:    list  = []
    critical_paths:    list  = []

    while queue:
        current, depth = queue.popleft()
        if depth >= max_depth:
            continue

        for edge in graph.get(current, []):
            target   = edge["to"]
            edge_key = (edge["from"], edge["to"], edge.get("endpoint", ""))

            if edge_key in visited:
                continue
            visited.add(edge_key)

            impacted_services.add(target)
            impacted_edges.append({
                "source":           edge["from"],
                "target":           target,
                "depth":            depth + 1,
                "confidence":       edge.get("confidence", 0.0),
                "confidence_label": edge.get("confidence_label", "unknown"),
                "endpoint":         edge.get("endpoint", ""),
                "protocol":         edge.get("protocol", ""),
            })
            critical_paths.append(f"{edge['from']} \u2192 {target}")
            queue.append((target, depth + 1))

    direct_impacts  = sum(1 for e in impacted_edges if e["depth"] == 1)
    deep_impacts    = len(impacted_services)
    avg_confidence  = (
        sum(e["confidence"] for e in impacted_edges) / len(impacted_edges)
        if impacted_edges else 0.0
    )

    score = round((direct_impacts * 3) + (deep_impacts * 1.5) + (avg_confidence * 10), 2)

    if score >= 25:
        severity = "critical"
    elif score >= 15:
        severity = "high"
    elif score >= 8:
        severity = "medium"
    else:
        severity = "low"

    return {
        "service":            service_name,
        "score":              score,
        "severity":           severity,
        "direct_impacts":     direct_impacts,
        "deep_impacts":       deep_impacts,
        "impacted_services":  sorted(impacted_services),
        "edges":              impacted_edges,
        "critical_paths":     critical_paths[:20],
    }


def format_blast_radius(service_name: str, max_depth: int = 4) -> str:
    result = calculate_blast_radius_score(service_name, max_depth=max_depth)

    lines = [
        f"# Blast Radius \u2014 {service_name}",
        "",
        f"- Severity: {result['severity'].upper()}",
        f"- Blast Score: {result['score']}",
        f"- Direct impacts: {result['direct_impacts']}",
        f"- Total downstream services: {result['deep_impacts']}",
        "",
        "## Impacted Services",
        "",
    ]
    for svc in result["impacted_services"]:
        lines.append(f"- {svc}")

    lines += ["", "## Critical Paths", ""]
    for path in result["critical_paths"]:
        lines.append(f"- {path}")

    lines += ["", "## Dependency Edges", ""]
    for edge in result["edges"]:
        lines.append(
            f"- depth={edge['depth']} "
            f"{edge['source']} \u2192 {edge['target']} "
            f"via {edge.get('endpoint') or 'unknown'} "
            f"[{edge.get('protocol')}] "
            f"confidence={edge.get('confidence')} ({edge.get('confidence_label')})"
        )

    return "\n".join(lines)


def store_incident_pattern(
    incident_services: list[str],
    symptoms: list[str],
    root_cause: str = "",
    metadata: dict | None = None,
) -> str:
    dep_map  = load_dependency_map()
    metadata = metadata or {}
    dep_map.setdefault("incident_patterns", [])

    normalized      = sorted(set([*incident_services, *symptoms, root_cause]))
    fingerprint_raw = "|".join(normalized)
    fingerprint     = hashlib.sha256(fingerprint_raw.encode()).hexdigest()[:16]

    existing = next((p for p in dep_map["incident_patterns"] if p["fingerprint"] == fingerprint), None)

    if existing:
        existing["count"]    += 1
        existing["last_seen"] = now_iso()
    else:
        dep_map["incident_patterns"].append({
            "fingerprint":       fingerprint,
            "incident_services": incident_services,
            "symptoms":          symptoms,
            "root_cause":        root_cause,
            "metadata":          metadata,
            "created_at":        now_iso(),
            "count":             1,
        })

    dep_map["incident_patterns"] = dep_map["incident_patterns"][-5000:]
    save_dependency_map(dep_map)
    return fingerprint


def find_similar_incidents(
    incident_services: list[str],
    symptoms: list[str],
) -> list[dict]:
    dep_map     = load_dependency_map()
    patterns    = dep_map.get("incident_patterns", [])
    current_set = set(incident_services + symptoms)

    matches = []
    for pattern in patterns:
        historical = set(pattern.get("incident_services", []) + pattern.get("symptoms", []))
        if not historical:
            continue
        overlap    = len(current_set & historical)
        union      = len(current_set | historical)
        similarity = overlap / union if union else 0.0
        if similarity >= 0.30:
            matches.append({
                "fingerprint":       pattern["fingerprint"],
                "similarity":        round(similarity, 2),
                "incident_services": pattern["incident_services"],
                "symptoms":          pattern["symptoms"],
                "root_cause":        pattern.get("root_cause", ""),
                "count":             pattern.get("count", 1),
                "created_at":        pattern.get("created_at", ""),
            })

    return sorted(matches, key=lambda x: (x["similarity"], x["count"]), reverse=True)[:20]


def format_similar_incidents(
    incident_services: list[str],
    symptoms: list[str],
) -> str:
    matches = find_similar_incidents(incident_services=incident_services, symptoms=symptoms)

    lines = [
        "# Similar Incident Patterns",
        "",
        "## Current Incident",
        "",
        f"Services: {', '.join(incident_services)}",
        f"Symptoms: {', '.join(symptoms)}",
        "",
    ]

    if not matches:
        lines.append("No similar incidents found.")
        return "\n".join(lines)

    lines += ["## Similar Historical Incidents", ""]
    for match in matches:
        lines.append(
            f"- similarity={match['similarity']} seen={match['count']} times "
            f"root={match['root_cause'] or 'unknown'}"
        )
        lines.append(f"  services={', '.join(match['incident_services'])}")
        lines.append(f"  symptoms={', '.join(match['symptoms'])}")
        lines.append("")

    return "\n".join(lines)


def _get_service_outgoing(dep_map: dict, service: str) -> list[dict]:
    return [e for e in dep_map.get("edges", []) if e.get("from") == service and not e.get("stale")]


def _get_service_incoming(dep_map: dict, service: str) -> list[dict]:
    return [e for e in dep_map.get("edges", []) if e.get("to") == service and not e.get("stale")]


def compute_service_risk_score(
    service: str,
    symptoms: list[str] | None = None,
) -> dict:
    dep_map  = load_dependency_map()
    symptoms = symptoms or []
    score    = 0.0
    reasons  = []

    # Deployment risk
    versions = dep_map.get("service_versions", {})
    ver      = versions.get(service, {})
    if ver.get("updated_at"):
        deployed_dt = parse_iso(ver["updated_at"])
        if deployed_dt:
            age_min = (datetime.now(timezone.utc) - deployed_dt).total_seconds() / 60
            if age_min <= 30:
                score += 0.35
                reasons.append(f"recent deployment ({int(age_min)}m ago)")

    # Symptom risk
    risky_keywords = {
        "timeout":          0.20,
        "latency":          0.15,
        "retry":            0.15,
        "5xx":              0.25,
        "oom":              0.40,
        "crash":            0.50,
        "kafka lag":        0.20,
        "grpc unavailable": 0.30,
    }
    for symptom in symptoms:
        s = symptom.lower()
        for keyword, value in risky_keywords.items():
            if keyword in s:
                score += value
                reasons.append(f"symptom={keyword}")

    # Dependency blast amplification
    outgoing = _get_service_outgoing(dep_map, service)
    incoming = _get_service_incoming(dep_map, service)

    if len(incoming) >= 5:
        score += 0.25
        reasons.append(f"high inbound dependency ({len(incoming)})")
    if len(outgoing) >= 10:
        score += 0.15
        reasons.append(f"high outbound dependency ({len(outgoing)})")

    score = min(score, 1.0)

    if score >= 0.75:
        level = "critical"
    elif score >= 0.50:
        level = "high"
    elif score >= 0.25:
        level = "medium"
    else:
        level = "low"

    return {"service": service, "score": round(score, 2), "level": level, "reasons": reasons}


def predict_incident_risk(
    impacted_services: list[str],
    symptoms: list[str],
) -> list[dict]:
    return sorted(
        [compute_service_risk_score(svc, symptoms=symptoms) for svc in impacted_services],
        key=lambda x: x["score"],
        reverse=True,
    )


def format_incident_predictions(
    impacted_services: list[str],
    symptoms: list[str],
) -> str:
    risks = predict_incident_risk(impacted_services=impacted_services, symptoms=symptoms)

    lines = ["# Predictive Incident Risk", ""]
    if not risks:
        lines.append("No predictions available.")
        return "\n".join(lines)

    emoji_map = {"low": "\U0001f7e2", "medium": "\U0001f7e1", "high": "\U0001f7e0", "critical": "\U0001f534"}
    for risk in risks:
        emoji = emoji_map.get(risk["level"], "\u26aa")
        lines.append(f"{emoji} {risk['service']} risk={risk['score']} level={risk['level']}")
        for reason in risk["reasons"]:
            lines.append(f"  - {reason}")
        lines.append("")

    return "\n".join(lines)


def store_incident_memory(
    title: str,
    impacted_services: list[str],
    symptoms: list[str],
    root_cause: str,
    mitigation: str,
    resolution: str = "",
    metadata: dict | None = None,
) -> dict:
    dep_map  = load_dependency_map()
    metadata = metadata or {}
    dep_map.setdefault("incident_memory", [])

    raw_id     = f"{title}|{root_cause}|{now_iso()}"
    memory_id  = hashlib.sha256(raw_id.encode()).hexdigest()[:16]

    memory = {
        "id":                memory_id,
        "title":             title,
        "impacted_services": impacted_services,
        "symptoms":          symptoms,
        "root_cause":        root_cause,
        "mitigation":        mitigation,
        "resolution":        resolution,
        "metadata":          metadata,
        "created_at":        now_iso(),
    }

    dep_map["incident_memory"].append(memory)
    dep_map["incident_memory"] = dep_map["incident_memory"][-10000:]
    save_dependency_map(dep_map)
    return memory


def search_incident_memory(
    impacted_services: list[str],
    symptoms: list[str],
) -> list[dict]:
    dep_map  = load_dependency_map()
    memories = dep_map.get("incident_memory", [])
    current  = set(impacted_services + symptoms)

    matches = []
    for memory in memories:
        historical = set(
            memory.get("impacted_services", []) + memory.get("symptoms", [])
        )
        if not historical:
            continue
        overlap    = len(current & historical)
        union      = len(current | historical)
        similarity = overlap / union if union else 0.0
        if similarity >= 0.25:
            matches.append({"similarity": round(similarity, 2), **memory})

    return sorted(matches, key=lambda x: x["similarity"], reverse=True)[:20]


def recommend_mitigations(
    impacted_services: list[str],
    symptoms: list[str],
) -> list[dict]:
    return [
        {
            "similarity": m["similarity"],
            "root_cause": m["root_cause"],
            "mitigation": m["mitigation"],
            "resolution": m.get("resolution", ""),
        }
        for m in search_incident_memory(impacted_services, symptoms)
    ]


def format_mitigation_recommendations(
    impacted_services: list[str],
    symptoms: list[str],
) -> str:
    recommendations = recommend_mitigations(impacted_services, symptoms)
    lines = ["# Recommended Mitigations", ""]

    if not recommendations:
        lines.append("No historical mitigations found.")
        return "\n".join(lines)

    for idx, r in enumerate(recommendations, start=1):
        lines += [
            f"## Recommendation {idx}",
            "",
            f"- similarity={r['similarity']}",
            f"- root_cause={r['root_cause']}",
            f"- mitigation={r['mitigation']}",
        ]
        if r.get("resolution"):
            lines.append(f"- resolution={r['resolution']}")
        lines.append("")

    return "\n".join(lines)


def create_graph_snapshot(reason: str = "") -> dict:
    """Save a full snapshot of current edges for time-travel RCA."""
    dep_map = load_dependency_map()
    dep_map.setdefault("snapshots", [])

    snapshot = {
        "created_at": now_iso(),
        "reason":     reason,
        "edges": [
            {
                "source":   e.get("from", ""),
                "target":   e.get("to", ""),
                "endpoint": e.get("endpoint", ""),
                "protocol": e.get("protocol", ""),
            }
            for e in dep_map.get("edges", [])
        ],
    }

    dep_map["snapshots"].append(snapshot)
    dep_map["snapshots"] = dep_map["snapshots"][-200:]
    save_dependency_map(dep_map)
    return snapshot


def get_snapshot_before_time(timestamp: str) -> dict | None:
    dep_map   = load_dependency_map()
    snapshots = dep_map.get("snapshots", [])
    target_dt = parse_iso(timestamp)
    if not snapshots or not target_dt:
        return None

    valid = [
        s for s in snapshots
        if parse_iso(s.get("created_at", "")) and parse_iso(s["created_at"]) <= target_dt
    ]
    return sorted(valid, key=lambda x: x["created_at"], reverse=True)[0] if valid else None


def compare_snapshots(older_timestamp: str, newer_timestamp: str) -> dict:
    older = get_snapshot_before_time(older_timestamp)
    newer = get_snapshot_before_time(newer_timestamp)

    if not older or not newer:
        return {"added": [], "removed": []}

    def edge_set(snapshot: dict) -> set:
        return {(e["source"], e["target"], e.get("endpoint", "")) for e in snapshot["edges"]}

    old_edges = edge_set(older)
    new_edges = edge_set(newer)

    return {
        "added":   list(new_edges - old_edges),
        "removed": list(old_edges - new_edges),
    }


def format_graph_changes(older_timestamp: str, newer_timestamp: str) -> str:
    diff  = compare_snapshots(older_timestamp, newer_timestamp)
    lines = ["# Topology Changes", ""]

    if not diff["added"] and not diff["removed"]:
        lines.append("No topology changes.")
        return "\n".join(lines)

    if diff["added"]:
        lines += ["## Added Dependencies", ""]
        for e in diff["added"]:
            lines.append(f"+ {e[0]} \u2192 {e[1]} {e[2]}")
        lines.append("")

    if diff["removed"]:
        lines += ["## Removed Dependencies", ""]
        for e in diff["removed"]:
            lines.append(f"- {e[0]} \u2192 {e[1]} {e[2]}")
        lines.append("")

    return "\n".join(lines)


def build_historical_causal_chain(root_service: str, timestamp: str) -> str:
    snapshot = get_snapshot_before_time(timestamp)
    if not snapshot:
        return "No historical snapshot found."

    reverse_map: dict[str, list] = defaultdict(list)
    for edge in snapshot["edges"]:
        reverse_map[edge["source"]].append(edge["target"])

    visited: set = set()
    lines = ["# Historical Causal Chain", ""]

    def dfs(service: str, depth: int) -> None:
        if service in visited:
            return
        visited.add(service)
        indent = "  " * depth
        lines.append(f"{indent}\u2022 {service}")
        for impacted in reverse_map.get(service, []):
            dfs(impacted, depth + 1)

    dfs(root_service, 0)
    return "\n".join(lines)


def register_deployment(
    service: str,
    commit_id: str,
    deployed_at: str,
    author: str = "",
    mr_title: str = "",
) -> dict:
    """Register a deployment with author and MR metadata."""
    dep_map = load_dependency_map()
    dep_map.setdefault("deployment_registry", {})
    entry = {
        "commit_id":   commit_id,
        "deployed_at": deployed_at,
        "author":      author,
        "mr_title":    mr_title,
        "updated_at":  now_iso(),
    }
    dep_map["deployment_registry"][service] = entry
    save_dependency_map(dep_map)
    return entry


def get_recent_deployments_registry(within_minutes: int = 120) -> list[dict]:
    """Get recent deployments from the registry (keyed by service)."""
    dep_map = load_dependency_map()
    registry = dep_map.get("deployment_registry", {})
    now_dt   = datetime.now(timezone.utc)
    recent   = []
    for service, dep in registry.items():
        dep_dt = parse_iso(dep.get("deployed_at", ""))
        if not dep_dt:
            continue
        age_min = (now_dt - dep_dt).total_seconds() / 60
        if age_min <= within_minutes:
            recent.append({"service": service, "age_minutes": int(age_min), **dep})
    return sorted(recent, key=lambda x: x["age_minutes"])


def correlate_incident_with_deployments(
    impacted_services: list[str],
    incident_time: str = "",
) -> list[dict]:
    recent       = find_recent_deployments(
        incident_time=incident_time,
        within_minutes=180,
    ) if incident_time else get_recent_deployments_registry(within_minutes=180)
    impacted_set = set(impacted_services)
    correlations = []

    for dep in recent:
        service = dep["service"]
        if service in impacted_set:
            correlations.append({**dep, "correlation": "direct", "confidence": 0.90})
            continue
        # Check if this service has downstream edges into impacted services
        dep_map  = load_dependency_map()
        outgoing = _get_service_outgoing(dep_map, service)
        overlap  = {e["to"] for e in outgoing} & impacted_set
        if overlap:
            correlations.append({
                **dep,
                "correlation": "downstream",
                "impacted":    list(overlap),
                "confidence":  0.70,
            })

    return sorted(correlations, key=lambda x: x["confidence"], reverse=True)


def format_deployment_correlations(impacted_services: list[str]) -> str:
    correlations = correlate_incident_with_deployments(impacted_services)
    lines = ["# Deployment Correlation", ""]

    if not correlations:
        lines.append("No recent deployments correlated.")
        return "\n".join(lines)

    for c in correlations:
        emoji = "\U0001f534" if c["confidence"] >= 0.8 else "\U0001f7e0"
        lines.append(f"{emoji} {c['service']} deployment ({c['age_minutes']}m ago)")
        lines.append(f"  - correlation={c['correlation']}")
        lines.append(f"  - confidence={c['confidence']}")
        if c.get("commit_id"):
            lines.append(f"  - commit={c['commit_id']}")
        if c.get("mr_title"):
            lines.append(f"  - MR={c['mr_title']}")
        if c.get("impacted"):
            lines.append(f"  - impacted={', '.join(c['impacted'])}")
        lines.append("")

    return "\n".join(lines)


def record_service_deployment(
    service_name: str,
    commit_sha: str,
    deployed_at: str | None = None,
    environment: str = "prod",
) -> dict:
    dep_map = load_dependency_map()
    dep_map.setdefault("deployments", [])

    deployment = {
        "service":      service_name,
        "commit_sha":   commit_sha,
        "environment":  environment,
        "deployed_at":  deployed_at or now_iso(),
    }

    dep_map["deployments"].append(deployment)
    dep_map["deployments"] = dep_map["deployments"][-5000:]
    save_dependency_map(dep_map)
    return deployment


def find_recent_deployments(
    incident_time: str | None = None,
    within_minutes: int = 120,
) -> list[dict]:
    dep_map     = load_dependency_map()
    deployments = dep_map.get("deployments", [])
    incident_dt = parse_iso(incident_time or now_iso())

    matches = []
    for dep in deployments:
        dep_dt = parse_iso(dep.get("deployed_at", ""))
        if not dep_dt or not incident_dt:
            continue
        delta_min = abs((incident_dt - dep_dt).total_seconds()) / 60
        if delta_min <= within_minutes:
            matches.append({
                **dep,
                "minutes_from_incident": round(delta_min, 1),
                "suspicion_score":       round(max(0.10, 1 - (delta_min / within_minutes)), 2),
            })

    return sorted(matches, key=lambda x: (x["suspicion_score"], -x["minutes_from_incident"]), reverse=True)


def build_deployment_aware_rca(
    incident_services: list[str],
    incident_time: str | None = None,
) -> dict:
    causal      = build_causal_chain(incident_services=incident_services)
    deployments = find_recent_deployments(incident_time=incident_time, within_minutes=180)
    impacted    = set(incident_services)
    root_svcs   = {r["service"] for r in causal["likely_roots"]}

    likely_related = [
        dep for dep in deployments
        if dep["service"] in impacted or dep["service"] in root_svcs
    ]

    return {
        "incident_services":   incident_services,
        "likely_roots":        causal["likely_roots"],
        "causal_paths":        causal["causal_paths"],
        "related_deployments": likely_related,
    }


def format_deployment_aware_rca(incident_services: list[str]) -> str:
    result = build_deployment_aware_rca(incident_services=incident_services)

    lines = ["# Deployment-Aware RCA", "", "## Incident Services", ""]
    for svc in incident_services:
        lines.append(f"- {svc}")

    lines += ["", "## Likely Root Causes", ""]
    for root in result["likely_roots"]:
        lines.append(f"- {root['service']} (score={root['score']})")

    lines += ["", "## Related Deployments", ""]
    if not result["related_deployments"]:
        lines.append("- No suspicious deployments found")
    else:
        for dep in result["related_deployments"]:
            lines.append(
                f"- {dep['service']} commit={dep['commit_sha']} "
                f"{dep['minutes_from_incident']}m before incident "
                f"(suspicion={dep['suspicion_score']})"
            )

    lines += ["", "## Causal Paths", ""]
    for path in result["causal_paths"][:15]:
        lines.append(f"- score={path['score']} | " + " \u2192 ".join(path["path"]))

    return "\n".join(lines)


def build_causal_chain(incident_services: list[str], max_depth: int = 5) -> dict:
    dep_map = load_dependency_map()
    edges   = [e for e in dep_map.get("edges", []) if not e.get("stale")]

    downstream: dict[str, list] = defaultdict(list)
    upstream:   dict[str, list] = defaultdict(list)
    for edge in edges:
        downstream[edge["from"]].append(edge)
        upstream[edge["to"]].append(edge)

    root_scores  = Counter()
    causal_paths = []

    for svc in incident_services:
        queue   = deque([(svc, [], 0)])
        visited: set = set()

        while queue:
            current, path, depth = queue.popleft()
            if depth > max_depth:
                continue

            for edge in upstream.get(current, []):
                source   = edge["from"]
                edge_key = (source, current, edge.get("endpoint", ""))

                if edge_key in visited:
                    continue
                visited.add(edge_key)

                confidence = edge.get("confidence", 0.5)
                score      = confidence * (1 / (depth + 1))
                root_scores[source] += score

                new_path = [f"{source} \u2192 {current}"] + path
                causal_paths.append({
                    "root_candidate": source,
                    "path":           new_path,
                    "depth":          depth + 1,
                    "score":          round(score, 3),
                })
                queue.append((source, new_path, depth + 1))

    ranked_roots = sorted(
        [{"service": svc, "score": round(score, 3)} for svc, score in root_scores.items()],
        key=lambda x: x["score"],
        reverse=True,
    )

    return {
        "incident_services": incident_services,
        "likely_roots":      ranked_roots[:10],
        "causal_paths":      sorted(causal_paths, key=lambda x: x["score"], reverse=True)[:30],
    }


def format_causal_chain_analysis(incident_services: list[str]) -> str:
    result = build_causal_chain(incident_services=incident_services)

    lines = [
        "# Causal Chain Analysis",
        "",
        "## Incident Services",
        "",
    ]
    for svc in incident_services:
        lines.append(f"- {svc}")

    lines += ["", "## Most Likely Root Causes", ""]
    for root in result["likely_roots"]:
        lines.append(f"- {root['service']} (score={root['score']})")

    lines += ["", "## Causal Paths", ""]
    for path in result["causal_paths"]:
        lines.append(f"- score={path['score']} | " + " \u2192 ".join(path["path"]))

    return "\n".join(lines)


def get_dependencies_at_time(
    service_name: str,
    timestamp: str,
    within_minutes: int = 120,
) -> list[dict]:
    dep_map    = load_dependency_map()
    target_dt  = parse_iso(timestamp)
    if not target_dt:
        return []

    relevant = []
    for edge in dep_map.get("edges", []):
        if edge.get("from") != service_name:
            continue
        matched = any(
            abs((target_dt - parse_iso(obs["timestamp"])).total_seconds()) / 60 <= within_minutes
            for obs in edge.get("timeline", [])
            if parse_iso(obs.get("timestamp"))
        )
        if matched:
            relevant.append({
                "target":         edge["to"],
                "endpoint":       edge.get("endpoint", ""),
                "protocol":       edge.get("protocol", ""),
                "confidence":     edge.get("confidence", 0.0),
                "last_seen":      edge.get("last_seen", ""),
                "observed_count": edge.get("observations", 0),
            })

    return sorted(relevant, key=lambda x: (x["confidence"], x["observed_count"]), reverse=True)


def analyze_dependency_evolution(service_name: str) -> list[dict]:
    dep_map = load_dependency_map()
    return sorted(
        [
            {
                "target":         edge["to"],
                "endpoint":       edge.get("endpoint", ""),
                "protocol":       edge.get("protocol", ""),
                "first_seen":     edge.get("first_seen", ""),
                "last_seen":      edge.get("last_seen", ""),
                "observed_count": edge.get("observations", 0),
                "confidence":     edge.get("confidence", 0.0),
                "stale":          edge.get("stale", False),
            }
            for edge in dep_map.get("edges", [])
            if edge.get("from") == service_name
        ],
        key=lambda x: x["observed_count"],
        reverse=True,
    )


def format_temporal_dependencies(service_name: str, timestamp: str) -> str:
    edges = get_dependencies_at_time(service_name=service_name, timestamp=timestamp)
    lines = [
        "# Dependencies At Time",
        "",
        f"Service: {service_name}",
        f"Timestamp: {timestamp}",
        "",
    ]
    if not edges:
        lines.append("No dependencies found near this timestamp.")
        return "\n".join(lines)
    for edge in edges:
        lines.append(
            f"- {service_name} \u2192 {edge['target']} "
            f"via {edge['endpoint'] or 'unknown'} [{edge['protocol']}] "
            f"confidence={edge['confidence']} observed={edge['observed_count']}"
        )
    return "\n".join(lines)


def format_dependency_evolution(service_name: str) -> str:
    evolution = analyze_dependency_evolution(service_name=service_name)
    lines = ["# Dependency Evolution", "", f"Service: {service_name}", ""]
    if not evolution:
        lines.append("No dependency evolution found.")
        return "\n".join(lines)
    for item in evolution:
        stale = " STALE" if item["stale"] else ""
        lines.append(
            f"- {service_name} \u2192 {item['target']} "
            f"via {item['endpoint'] or 'unknown'} [{item['protocol']}] "
            f"confidence={item['confidence']} observed={item['observed_count']} "
            f"first={item['first_seen']} last={item['last_seen']}{stale}"
        )
    return "\n".join(lines)


def build_causal_chain_downstream(root_service: str, max_depth: int = 5) -> list[dict]:
    """DFS downstream from root_service — builds impact chain."""
    dep_map = load_dependency_map()
    visited: set = set()
    chain:   list = []

    def dfs(service: str, depth: int) -> None:
        if depth > max_depth or service in visited:
            return
        visited.add(service)

        outgoing = _get_service_outgoing(dep_map, service)
        node = {"service": service, "depth": depth, "impacts": [e["to"] for e in outgoing]}
        chain.append(node)

        for edge in outgoing:
            dfs(edge["to"], depth + 1)

    dfs(root_service, 0)
    return chain


def format_causal_chain_downstream(root_service: str) -> str:
    chain = build_causal_chain_downstream(root_service=root_service)
    lines = ["# Incident Causal Chain", ""]
    if not chain:
        lines.append("No causal chain found.")
        return "\n".join(lines)
    for node in chain:
        indent = "  " * node["depth"]
        lines.append(f"{indent}\u2022 {node['service']}")
        for impact in node["impacts"]:
            lines.append(f"{indent}  \u2514\u2500 impacts \u2192 {impact}")
    return "\n".join(lines)


def generate_mermaid_causal_graph(root_service: str) -> str:
    chain  = build_causal_chain_downstream(root_service=root_service)
    lines  = ["```mermaid", "graph TD"]
    added: set = set()
    for node in chain:
        for impact in node["impacts"]:
            edge = (node["service"], impact)
            if edge not in added:
                added.add(edge)
                lines.append(f"  {node['service']} --> {impact}")
    lines.append("```")
    return "\n".join(lines)


def infer_probable_root_cause(impacted_services: list[str]) -> dict | None:
    dep_map = load_dependency_map()
    scores: dict[str, float] = {}

    for service in impacted_services:
        for edge in dep_map.get("edges", []):
            if edge.get("to") == service and not edge.get("stale"):
                src = edge["from"]
                scores[src] = scores.get(src, 0.0) + edge.get("confidence", 0.5)

    if not scores:
        return None

    best = max(scores.items(), key=lambda x: x[1])
    return {"service": best[0], "score": round(best[1], 2)}


def get_downstream_services(service_name: str, max_depth: int = 3) -> dict:
    dep_map = load_dependency_map()
    edges   = dep_map.get("edges", [])

    visited = set()
    result  = []

    def walk(current: str, depth: int, path: list[str]):
        if depth > max_depth:
            return

        for edge in edges:
            if edge.get("from") != current:
                continue

            target = edge.get("to")
            if not target:
                continue

            edge_id = (current, target, edge.get("endpoint", ""))
            if edge_id in visited:
                continue

            visited.add(edge_id)

            item = {
                "source":           current,
                "target":           target,
                "endpoint":         edge.get("endpoint", ""),
                "protocol":         edge.get("protocol", edge.get("call_type", "unknown")),
                "confidence":       edge.get("confidence", 0.0),
                "confidence_label": edge.get("confidence_label", "very_low"),
                "stale":            edge.get("stale", False),
                "depth":            depth,
                "path":             path + [target],
            }
            result.append(item)

            walk(target, depth + 1, path + [target])

    walk(service_name, 1, [service_name])

    return {
        "service":            service_name,
        "max_depth":          max_depth,
        "blast_radius_count": len({r["target"] for r in result}),
        "edges":              result,
    }


def format_dependency_map_with_confidence() -> str:
    dep_map = load_dependency_map()
    edges   = dep_map.get("edges", [])

    if not edges:
        return "No dependency edges found."

    refresh_stale_edges()
    dep_map = load_dependency_map()
    edges   = dep_map.get("edges", [])

    lines = [
        "**Service Dependency Map**",
        f"Total edges: {len(edges)}",
        "",
    ]

    for edge in sorted(edges, key=lambda e: (e.get("from", ""), e.get("to", ""))):
        stale    = " ⚠️ STALE" if edge.get("stale") else ""
        endpoint = edge.get("endpoint") or "*unknown endpoint*"
        protocol = edge.get("protocol", edge.get("call_type", "unknown"))
        confidence = edge.get("confidence", 0.0)
        label    = edge.get("confidence_label", "very_low")

        lines.append(
            f"- **{edge.get('from')}** → **{edge.get('to')}** "
            f"`{endpoint}` [{protocol}] "
            f"confidence={confidence} ({label}){stale}"
        )

    return "\n".join(lines)


def detect_runtime_stale_edges(stale_after_days: int = 14) -> list[dict]:
    """Flag edges whose last_seen_runtime is older than stale_after_days."""
    dep_map = load_dependency_map()
    now_dt = datetime.now(timezone.utc)
    stale = []
    for edge in dep_map.get("edges", []):
        last_seen = parse_iso(edge.get("last_seen_runtime"))
        if not last_seen:
            continue
        age_days = (now_dt - last_seen).days
        if age_days >= stale_after_days:
            edge["runtime_stale"] = True
            edge["runtime_stale_days"] = age_days
            stale.append({
                "from":               edge.get("from"),
                "to":                 edge.get("to"),
                "last_seen_runtime":  edge.get("last_seen_runtime"),
                "runtime_stale_days": age_days,
            })
    if stale:
        save_dependency_map(dep_map)
    return stale


def explain_service_dependency(source_service: str, target_service: str) -> str:
    dep_map = load_dependency_map()
    matches = [
        e for e in dep_map.get("edges", [])
        if e.get("from") == source_service and e.get("to") == target_service
    ]

    if not matches:
        return f"No known dependency found from {source_service} to {target_service}."

    lines = [
        f"**Dependency: {source_service} → {target_service}**",
        "",
    ]

    for edge in matches:
        lines.append(f"- Endpoint: `{edge.get('endpoint') or 'unknown'}`")
        lines.append(f"  Protocol: `{edge.get('protocol', edge.get('call_type', 'unknown'))}`")
        lines.append(f"  Confidence: `{edge.get('confidence', 0.0)}` ({edge.get('confidence_label', 'very_low')})")
        lines.append(f"  Observations: `{edge.get('observations', 0)}`")
        lines.append(f"  Last seen: `{edge.get('last_seen', 'unknown')}`")
        lines.append(f"  Sources: `{', '.join(k for k, v in edge.get('sources', {}).items() if v)}`")
        if edge.get("stale"):
            lines.append("  ⚠️ This edge is stale and should be revalidated.")
        lines.append("")

    return "\n".join(lines)
