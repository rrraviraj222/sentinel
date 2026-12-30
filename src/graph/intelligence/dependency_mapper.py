"""
Auto-Generated Service Dependency Mapper
=========================================
Builds dependency maps automatically from traces, logs, K8s services, and HTTP calls.
No LLM calls. Pure data processing.
"""

from collections import defaultdict
from typing import Any


def build_dependency_map_from_traces(traces: list[dict]) -> dict:
    """Build dependency map from trace spans.
    Each trace should have upstream_service and downstream_service."""
    edges = defaultdict(lambda: {"count": 0, "confidence": 0.0, "latencies": []})

    for trace in traces:
        upstream = (
            trace.get("upstream_service")
            or trace.get("parent_service")
            or trace.get("source")
        )
        downstream = (
            trace.get("downstream_service")
            or trace.get("service")
            or trace.get("target")
        )

        if not upstream or not downstream or upstream == downstream:
            continue

        key = (upstream, downstream)
        edges[key]["count"] += 1

        latency = trace.get("latency_ms", 0)
        if latency:
            edges[key]["latencies"].append(latency)

    # Calculate confidence based on call frequency
    max_count = max((e["count"] for e in edges.values()), default=1)

    result = {}
    for (src, dst), data in edges.items():
        confidence = min(0.3 + (data["count"] / max_count) * 0.7, 1.0)
        avg_latency = (
            sum(data["latencies"]) / len(data["latencies"])
            if data["latencies"]
            else 0
        )

        if src not in result:
            result[src] = []

        result[src].append({
            "target": dst,
            "confidence": round(confidence, 3),
            "call_count": data["count"],
            "avg_latency_ms": round(avg_latency, 2),
        })

    return result


def build_dependency_map_from_k8s(services: list[dict], ingresses: list[dict] = None) -> dict:
    """Build dependency map from Kubernetes service/ingress metadata.
    Infers dependencies from service selectors, annotations, and ingress rules."""
    edges = {}

    for svc in services:
        name = svc.get("name", "")
        namespace = svc.get("namespace", "")
        annotations = svc.get("annotations", {}) or {}

        # Check for explicit dependency annotations
        deps = annotations.get("dependencies", "")
        if deps:
            dep_list = [d.strip() for d in deps.split(",") if d.strip()]
            edges[name] = [
                {"target": d, "confidence": 0.7, "source": "annotation"}
                for d in dep_list
            ]

        # Check for upstream annotations
        upstream = annotations.get("upstream", "")
        if upstream:
            for u in upstream.split(","):
                u = u.strip()
                if u:
                    if u not in edges:
                        edges[u] = []
                    edges[u].append({
                        "target": name,
                        "confidence": 0.6,
                        "source": "annotation",
                    })

    # Ingress -> service mapping
    if ingresses:
        for ingress in ingresses:
            ingress_name = ingress.get("name", "ingress")
            backends = ingress.get("backends", []) or []
            for backend in backends:
                svc_name = backend.get("service", "")
                if svc_name:
                    if ingress_name not in edges:
                        edges[ingress_name] = []
                    edges[ingress_name].append({
                        "target": svc_name,
                        "confidence": 0.9,
                        "source": "ingress",
                    })

    return edges


def build_dependency_map_from_logs(log_entries: list[dict]) -> dict:
    """Infer dependencies from HTTP call patterns in logs.
    Looks for outbound HTTP calls, gRPC calls, and connection patterns."""
    edges = defaultdict(lambda: {"count": 0, "confidence": 0.0})

    http_patterns = ["http://", "https://", "grpc://"]

    for entry in log_entries:
        source = entry.get("service", "") or entry.get("source", "")
        message = str(entry.get("message", "")).lower()

        if not source:
            continue

        # Look for outbound calls
        for pattern in http_patterns:
            if pattern in message:
                # Try to extract target service from URL
                target = _extract_service_from_url(message, pattern)
                if target and target != source:
                    key = (source, target)
                    edges[key]["count"] += 1

    # Calculate confidence
    max_count = max((e["count"] for e in edges.values()), default=1)

    result = {}
    for (src, dst), data in edges.items():
        confidence = min(0.2 + (data["count"] / max_count) * 0.5, 0.7)
        if src not in result:
            result[src] = []
        result[src].append({
            "target": dst,
            "confidence": round(confidence, 3),
            "call_count": data["count"],
            "source": "log_inference",
        })

    return result


def _extract_service_from_url(message: str, pattern: str) -> str:
    """Extract service name from a URL in a log message."""
    try:
        idx = message.index(pattern)
        url_part = message[idx + len(pattern):]
        # Get host part
        host = url_part.split("/")[0].split(":")[0]
        # Remove common suffixes
        for suffix in [".svc.cluster.local", ".default", ".internal"]:
            host = host.replace(suffix, "")
        return host if host and "." not in host else ""
    except (ValueError, IndexError):
        return ""


def merge_dependency_maps(*maps: dict) -> dict:
    """Merge multiple dependency maps, keeping highest confidence per edge."""
    merged = defaultdict(dict)

    for dep_map in maps:
        for source, targets in dep_map.items():
            target_list = targets if isinstance(targets, list) else [targets]
            for target_info in target_list:
                if isinstance(target_info, dict):
                    target_name = target_info.get("target", "")
                    confidence = target_info.get("confidence", 0.3)
                else:
                    target_name = str(target_info)
                    confidence = 0.5

                if not target_name:
                    continue

                existing = merged[source].get(target_name, {})
                existing_conf = existing.get("confidence", 0.0)

                if confidence > existing_conf:
                    merged[source][target_name] = {
                        "target": target_name,
                        "confidence": confidence,
                        "call_count": target_info.get("call_count", 0) if isinstance(target_info, dict) else 0,
                    }

    # Convert back to list format
    result = {}
    for source, targets in merged.items():
        result[source] = list(targets.values())

    return result


def dependency_neighbors(service: str, dependency_map: dict) -> dict:
    """Get immediate upstream and downstream neighbors."""
    service_lower = service.lower().strip()

    downstreams = []
    upstreams = []

    for src, targets in dependency_map.items():
        target_list = targets if isinstance(targets, list) else [targets]
        target_names = []

        for t in target_list:
            if isinstance(t, dict):
                target_names.append(t.get("target", "").lower().strip())
            else:
                target_names.append(str(t).lower().strip())

        if src.lower().strip() == service_lower:
            downstreams.extend(target_names)

        if service_lower in target_names:
            upstreams.append(src)

    return {
        "service": service,
        "upstreams": list(set(upstreams)),
        "downstreams": list(set(downstreams)),
    }


def dependency_centrality(dependency_map: dict) -> dict:
    """Calculate simple centrality scores for each service.
    Higher score = more connections = more critical."""
    in_degree = defaultdict(int)
    out_degree = defaultdict(int)

    for src, targets in dependency_map.items():
        target_list = targets if isinstance(targets, list) else [targets]
        for t in target_list:
            target_name = t.get("target", "") if isinstance(t, dict) else str(t)
            if target_name:
                out_degree[src] += 1
                in_degree[target_name] += 1

    all_services = set(list(in_degree.keys()) + list(out_degree.keys()))
    max_degree = max(
        max(in_degree.values(), default=1),
        max(out_degree.values(), default=1),
    )

    scores = {}
    for svc in all_services:
        total = in_degree.get(svc, 0) + out_degree.get(svc, 0)
        scores[svc] = {
            "centrality": round(total / (max_degree * 2), 3),
            "in_degree": in_degree.get(svc, 0),
            "out_degree": out_degree.get(svc, 0),
        }

    return dict(sorted(scores.items(), key=lambda x: x[1]["centrality"], reverse=True))


def detect_critical_dependencies(dependency_map: dict, threshold: float = 0.7) -> list[dict]:
    """Detect critical single-point-of-failure dependencies.
    A service is critical if many others depend on it with high confidence."""
    in_edges = defaultdict(list)

    for src, targets in dependency_map.items():
        target_list = targets if isinstance(targets, list) else [targets]
        for t in target_list:
            if isinstance(t, dict):
                target_name = t.get("target", "")
                confidence = t.get("confidence", 0.5)
            else:
                target_name = str(t)
                confidence = 0.5

            if target_name:
                in_edges[target_name].append({
                    "source": src,
                    "confidence": confidence,
                })

    critical = []
    for service, dependents in in_edges.items():
        high_conf_deps = [d for d in dependents if d["confidence"] >= threshold]
        if len(high_conf_deps) >= 2:
            critical.append({
                "service": service,
                "dependent_count": len(dependents),
                "high_confidence_dependents": len(high_conf_deps),
                "dependents": [d["source"] for d in dependents],
                "risk_level": (
                    "critical" if len(high_conf_deps) >= 5
                    else "high" if len(high_conf_deps) >= 3
                    else "medium"
                ),
            })

    return sorted(critical, key=lambda x: x["high_confidence_dependents"], reverse=True)
