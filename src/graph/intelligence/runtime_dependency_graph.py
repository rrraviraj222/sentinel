"""
Runtime Dependency Graph Intelligence
=======================================
Converts runtime trace edges into causal dependency intelligence.
All in-memory — no external database.

Input: runtime_trace_edges from trace_analysis_node
Output: dependency risk scores, bottlenecks, cascading failures, critical services
"""

from collections import defaultdict

from src.common.logger import get_logger

logger = get_logger()


def analyze_runtime_dependencies(
    runtime_trace_edges: list[dict],
    existing_dependency_map: dict = None,
) -> dict:
    """Full runtime dependency analysis.

    Args:
        runtime_trace_edges: edges from trace_analysis_node
        existing_dependency_map: static/inferred map to merge with

    Returns:
        {
            "runtime_dependency_graph": {...},
            "dependency_risk_scores": [...],
            "bottleneck_services": [...],
            "cascading_failure_paths": [...],
            "critical_services": [...],
            "blast_amplifiers": [...],
        }
    """
    if not runtime_trace_edges:
        return _empty_result()

    # Build graph from edges
    graph = _build_graph(runtime_trace_edges)

    # Merge with existing static map if available
    if existing_dependency_map:
        graph = _merge_with_static(graph, existing_dependency_map)

    # Analyze
    risk_scores = _calculate_dependency_risk(graph)
    bottlenecks = _detect_bottlenecks(graph)
    cascading = _detect_cascading_failures(graph, runtime_trace_edges)
    critical = _detect_critical_services(graph)
    amplifiers = _detect_blast_amplifiers(graph)

    logger.info(
        f"Dependency analysis: {len(graph)} services, "
        f"{len(bottlenecks)} bottlenecks, "
        f"{len(critical)} critical, "
        f"{len(cascading)} cascade paths"
    )

    return {
        "runtime_dependency_graph": graph,
        "dependency_risk_scores": risk_scores,
        "bottleneck_services": bottlenecks,
        "cascading_failure_paths": cascading,
        "critical_services": critical,
        "blast_amplifiers": amplifiers,
    }


# ============================================================
# Graph Construction
# ============================================================


def _build_graph(edges: list[dict]) -> dict:
    """Build adjacency graph with edge metadata.

    Structure:
    {
        "service_a": {
            "downstreams": {
                "service_b": {
                    "call_count": 5,
                    "total_latency_ms": 2500,
                    "avg_latency_ms": 500,
                    "error_count": 2,
                    "error_rate": 0.4,
                    "has_timeout": False,
                    "confidence": 0.9,
                    "endpoints": ["GET /api/data"],
                    "protocols": ["http"],
                }
            },
            "upstreams": {"frontend": {...}},
            "metrics": {
                "in_degree": 1,
                "out_degree": 2,
                "total_calls_out": 10,
                "total_errors_out": 3,
                "avg_downstream_latency": 450,
            }
        }
    }
    """
    graph = defaultdict(lambda: {
        "downstreams": defaultdict(lambda: {
            "call_count": 0,
            "total_latency_ms": 0.0,
            "error_count": 0,
            "endpoints": set(),
            "protocols": set(),
            "confidence": 0.0,
            "trace_ids": set(),
        }),
        "upstreams": defaultdict(lambda: {"call_count": 0}),
        "metrics": {},
    })

    for edge in edges:
        source = edge.get("source", "")
        target = edge.get("target", "")

        if not source or not target or source == target:
            continue

        latency = edge.get("latency_ms", 0)
        has_error = edge.get("has_errors", False)
        endpoint = edge.get("endpoint", "")
        protocol = edge.get("protocol", "")
        confidence = edge.get("confidence", 0.5)
        trace_id = edge.get("trace_id", "")

        # Downstream edge
        ds = graph[source]["downstreams"][target]
        ds["call_count"] += 1
        ds["total_latency_ms"] += latency
        if has_error:
            ds["error_count"] += 1
        if endpoint:
            ds["endpoints"].add(endpoint)
        if protocol:
            ds["protocols"].add(protocol)
        ds["confidence"] = max(ds["confidence"], confidence)
        if trace_id:
            ds["trace_ids"].add(trace_id)

        # Upstream edge
        graph[target]["upstreams"][source]["call_count"] += 1

    # Calculate metrics and convert sets to lists
    result = {}
    for service, data in graph.items():
        downstreams = {}
        total_calls_out = 0
        total_errors_out = 0
        total_latency_out = 0.0

        for target, ds in data["downstreams"].items():
            avg_latency = ds["total_latency_ms"] / ds["call_count"] if ds["call_count"] > 0 else 0
            error_rate = ds["error_count"] / ds["call_count"] if ds["call_count"] > 0 else 0

            downstreams[target] = {
                "call_count": ds["call_count"],
                "avg_latency_ms": round(avg_latency, 2),
                "error_count": ds["error_count"],
                "error_rate": round(error_rate, 3),
                "has_timeout": avg_latency > 3000,
                "confidence": ds["confidence"],
                "endpoints": list(ds["endpoints"]),
                "protocols": list(ds["protocols"]),
            }

            total_calls_out += ds["call_count"]
            total_errors_out += ds["error_count"]
            total_latency_out += ds["total_latency_ms"]

        upstreams = {src: {"call_count": u["call_count"]} for src, u in data["upstreams"].items()}

        avg_downstream_latency = total_latency_out / total_calls_out if total_calls_out > 0 else 0

        result[service] = {
            "downstreams": downstreams,
            "upstreams": upstreams,
            "metrics": {
                "in_degree": len(upstreams),
                "out_degree": len(downstreams),
                "total_calls_out": total_calls_out,
                "total_errors_out": total_errors_out,
                "avg_downstream_latency": round(avg_downstream_latency, 2),
            },
        }

    return result


def _merge_with_static(runtime_graph: dict, static_map: dict) -> dict:
    """Merge static dependency map into runtime graph (runtime takes priority)."""
    for source, targets in static_map.items():
        if source not in runtime_graph:
            runtime_graph[source] = {"downstreams": {}, "upstreams": {}, "metrics": {}}

        target_list = targets if isinstance(targets, list) else [targets]
        for t in target_list:
            target_name = t.get("target", "") if isinstance(t, dict) else str(t)
            if not target_name:
                continue

            # Only add if not already discovered at runtime
            if target_name not in runtime_graph[source].get("downstreams", {}):
                runtime_graph[source]["downstreams"][target_name] = {
                    "call_count": 0,
                    "avg_latency_ms": 0,
                    "error_count": 0,
                    "error_rate": 0,
                    "has_timeout": False,
                    "confidence": t.get("confidence", 0.3) if isinstance(t, dict) else 0.3,
                    "endpoints": [],
                    "protocols": [],
                    "source": "static_map",
                }

    return runtime_graph


# ============================================================
# Risk Scoring
# ============================================================


def _calculate_dependency_risk(graph: dict) -> list[dict]:
    """Calculate risk score for each service based on dependency topology.

    Risk factors:
    - High in-degree (many depend on it)
    - High error rate on outbound calls
    - High latency on outbound calls
    - Single point of failure position
    """
    risks = []

    all_in_degrees = [d.get("metrics", {}).get("in_degree", 0) for d in graph.values()]
    max_in_degree = max(all_in_degrees) if all_in_degrees else 1

    for service, data in graph.items():
        metrics = data.get("metrics", {})
        downstreams = data.get("downstreams", {})

        in_degree = metrics.get("in_degree", 0)
        out_degree = metrics.get("out_degree", 0)
        total_errors = metrics.get("total_errors_out", 0)
        total_calls = metrics.get("total_calls_out", 0)
        avg_latency = metrics.get("avg_downstream_latency", 0)

        # Scoring components
        spof_score = in_degree / max(max_in_degree, 1)  # Single point of failure
        error_score = total_errors / max(total_calls, 1)  # Error rate
        latency_score = min(avg_latency / 5000, 1.0)  # Latency risk (5s = max)
        fanout_score = min(out_degree / 5, 1.0)  # Fanout risk

        # Weighted combination
        risk_score = (
            spof_score * 0.35
            + error_score * 0.30
            + latency_score * 0.20
            + fanout_score * 0.15
        )

        if risk_score >= 0.7:
            risk_level = "critical"
        elif risk_score >= 0.5:
            risk_level = "high"
        elif risk_score >= 0.3:
            risk_level = "medium"
        else:
            risk_level = "low"

        risks.append({
            "service": service,
            "risk_score": round(risk_score, 3),
            "risk_level": risk_level,
            "in_degree": in_degree,
            "out_degree": out_degree,
            "error_rate": round(error_score, 3),
            "avg_latency_ms": avg_latency,
            "breakdown": {
                "spof": round(spof_score, 3),
                "errors": round(error_score, 3),
                "latency": round(latency_score, 3),
                "fanout": round(fanout_score, 3),
            },
        })

    risks.sort(key=lambda r: r["risk_score"], reverse=True)
    return risks


# ============================================================
# Detection: Bottlenecks
# ============================================================


def _detect_bottlenecks(graph: dict) -> list[dict]:
    """Detect bottleneck services — high latency + high in-degree."""
    bottlenecks = []

    for service, data in graph.items():
        metrics = data.get("metrics", {})
        in_degree = metrics.get("in_degree", 0)
        avg_latency = metrics.get("avg_downstream_latency", 0)

        # Bottleneck = many callers + slow responses
        if in_degree >= 2 and avg_latency > 1000:
            bottlenecks.append({
                "service": service,
                "reason": "high_latency_high_fanin",
                "in_degree": in_degree,
                "avg_latency_ms": avg_latency,
                "severity": "critical" if avg_latency > 3000 else "high",
            })

        # Also check for high error rate with many callers
        total_errors = metrics.get("total_errors_out", 0)
        total_calls = metrics.get("total_calls_out", 0)
        error_rate = total_errors / max(total_calls, 1)

        if in_degree >= 2 and error_rate > 0.3:
            bottlenecks.append({
                "service": service,
                "reason": "high_error_rate_high_fanin",
                "in_degree": in_degree,
                "error_rate": round(error_rate, 3),
                "severity": "critical" if error_rate > 0.5 else "high",
            })

    # Deduplicate by service (keep highest severity)
    seen = {}
    for b in bottlenecks:
        svc = b["service"]
        if svc not in seen or _severity_rank(b["severity"]) > _severity_rank(seen[svc]["severity"]):
            seen[svc] = b

    return sorted(seen.values(), key=lambda b: _severity_rank(b["severity"]), reverse=True)


# ============================================================
# Detection: Cascading Failures
# ============================================================


def _detect_cascading_failures(graph: dict, edges: list[dict]) -> list[dict]:
    """Detect cascading failure paths — chains of errors propagating downstream."""
    # Find services with errors
    error_services = set()
    for edge in edges:
        if edge.get("has_errors"):
            error_services.add(edge.get("source", ""))
            error_services.add(edge.get("target", ""))

    error_services.discard("")

    if not error_services:
        return []

    # BFS from each error service to find cascade chains
    cascades = []

    for start_service in error_services:
        chain = _trace_error_chain(graph, start_service, error_services)
        if len(chain) >= 2:
            cascades.append({
                "origin": start_service,
                "chain": chain,
                "depth": len(chain),
                "services_affected": len(chain),
            })

    # Sort by depth (longest cascade first)
    cascades.sort(key=lambda c: c["depth"], reverse=True)

    # Deduplicate (remove chains that are subsets of longer ones)
    final = []
    seen_chains = set()
    for cascade in cascades:
        chain_key = "→".join(cascade["chain"])
        is_subset = any(chain_key in existing for existing in seen_chains)
        if not is_subset:
            final.append(cascade)
            seen_chains.add(chain_key)

    return final[:10]


def _trace_error_chain(graph: dict, start: str, error_services: set, max_depth: int = 5) -> list[str]:
    """Trace error propagation from a service downstream."""
    chain = [start]
    current = start
    visited = {start}

    for _ in range(max_depth):
        downstreams = graph.get(current, {}).get("downstreams", {})
        next_service = None

        for target, meta in downstreams.items():
            if target in visited:
                continue
            if target in error_services or meta.get("error_count", 0) > 0:
                next_service = target
                break

        if not next_service:
            break

        chain.append(next_service)
        visited.add(next_service)
        current = next_service

    return chain


# ============================================================
# Detection: Critical Services
# ============================================================


def _detect_critical_services(graph: dict) -> list[dict]:
    """Detect critical services — high centrality, many dependents."""
    critical = []

    for service, data in graph.items():
        in_degree = data.get("metrics", {}).get("in_degree", 0)
        out_degree = data.get("metrics", {}).get("out_degree", 0)
        centrality = in_degree + out_degree

        if in_degree >= 3 or centrality >= 4:
            critical.append({
                "service": service,
                "in_degree": in_degree,
                "out_degree": out_degree,
                "centrality": centrality,
                "dependents": list(data.get("upstreams", {}).keys()),
                "reason": (
                    "single_point_of_failure" if in_degree >= 3
                    else "high_centrality"
                ),
            })

    critical.sort(key=lambda c: c["centrality"], reverse=True)
    return critical


# ============================================================
# Detection: Blast Amplifiers
# ============================================================


def _detect_blast_amplifiers(graph: dict) -> list[dict]:
    """Detect services that amplify blast radius — high fanout + errors.

    A blast amplifier is a service that:
    - Has many downstream dependencies (fanout)
    - Is experiencing errors
    - Will propagate failure to all its downstreams
    """
    amplifiers = []

    for service, data in graph.items():
        downstreams = data.get("downstreams", {})
        metrics = data.get("metrics", {})

        out_degree = metrics.get("out_degree", 0)
        total_errors = metrics.get("total_errors_out", 0)

        if out_degree < 2:
            continue

        # Calculate amplification factor
        # High fanout + errors = high amplification
        error_rate = total_errors / max(metrics.get("total_calls_out", 1), 1)
        amplification = out_degree * (1 + error_rate)

        if amplification >= 3 or (out_degree >= 3 and error_rate > 0):
            amplifiers.append({
                "service": service,
                "fanout": out_degree,
                "error_rate": round(error_rate, 3),
                "amplification_factor": round(amplification, 2),
                "downstream_targets": list(downstreams.keys()),
                "risk": "critical" if amplification >= 5 else "high" if amplification >= 3 else "medium",
            })

    amplifiers.sort(key=lambda a: a["amplification_factor"], reverse=True)
    return amplifiers


# ============================================================
# Helpers
# ============================================================


def _severity_rank(severity: str) -> int:
    return {"critical": 4, "high": 3, "medium": 2, "low": 1}.get(severity, 0)


def _empty_result() -> dict:
    return {
        "runtime_dependency_graph": {},
        "dependency_risk_scores": [],
        "bottleneck_services": [],
        "cascading_failure_paths": [],
        "critical_services": [],
        "blast_amplifiers": [],
    }
