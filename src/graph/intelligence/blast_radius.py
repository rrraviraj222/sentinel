"""
Blast Radius Intelligence
==========================
Calculates downstream impact, customer impact, and dependency risk.
Uses weighted BFS propagation with service criticality weighting.
"""

from collections import deque, defaultdict


# Service criticality weights (configurable)
DEFAULT_CRITICALITY = {
    "frontend": 1.0,
    "api-gateway": 0.95,
    "auth": 0.9,
    "payment": 0.95,
    "database": 0.85,
    "cache": 0.7,
    "queue": 0.6,
    "monitoring": 0.3,
}


def calculate_blast_radius(
    source_service: str,
    dependency_map: dict,
    max_depth: int = 4,
    criticality_map: dict = None,
) -> dict:
    """Calculate blast radius using weighted BFS.

    Args:
        source_service: the failing service
        dependency_map: {service: [{target, confidence}, ...]}
        max_depth: max propagation depth
        criticality_map: {service: weight} for impact scoring
    """
    crit_map = criticality_map or DEFAULT_CRITICALITY

    visited = {}
    queue = deque([(source_service, 0, 1.0)])  # (service, depth, propagation_weight)
    impact_scores = {}

    while queue:
        service, depth, weight = queue.popleft()

        if service in visited or depth > max_depth:
            continue
        visited[service] = depth

        # Calculate impact score for this service
        criticality = _get_criticality(service, crit_map)
        impact = weight * criticality * (1.0 / (1 + depth * 0.3))  # Decay with depth

        impact_scores[service] = {
            "depth": depth,
            "propagation_weight": round(weight, 3),
            "criticality": criticality,
            "impact_score": round(impact, 3),
        }

        # Propagate to downstream services
        targets = dependency_map.get(service, [])
        target_list = targets if isinstance(targets, list) else [targets]

        for target in target_list:
            if isinstance(target, dict):
                target_name = target.get("target", "")
                edge_confidence = target.get("confidence", 0.5)
            else:
                target_name = str(target)
                edge_confidence = 0.5

            if not target_name or target_name in visited:
                continue

            downstream_weight = weight * edge_confidence * 0.7
            if downstream_weight > 0.05:
                queue.append((target_name, depth + 1, downstream_weight))

    # Remove source from impact (it's the cause, not impacted)
    impact_scores.pop(source_service, None)

    # Calculate aggregate scores
    total_impact = sum(s["impact_score"] for s in impact_scores.values())
    max_impact = max((s["impact_score"] for s in impact_scores.values()), default=0)

    # Severity classification
    if total_impact >= 3.0 or len(impact_scores) >= 8:
        severity = "critical"
    elif total_impact >= 1.5 or len(impact_scores) >= 5:
        severity = "high"
    elif total_impact >= 0.5 or len(impact_scores) >= 3:
        severity = "medium"
    else:
        severity = "low"

    return {
        "source_service": source_service,
        "severity": severity,
        "total_impact_score": round(total_impact, 3),
        "impacted_service_count": len(impact_scores),
        "max_depth_reached": max(visited.values()) if visited else 0,
        "impacted_services": dict(
            sorted(impact_scores.items(), key=lambda x: x[1]["impact_score"], reverse=True)
        ),
    }


def estimate_customer_impact(
    blast_radius: dict,
    customer_facing_services: list[str] = None,
) -> dict:
    """Estimate customer impact from blast radius.

    Args:
        blast_radius: output from calculate_blast_radius()
        customer_facing_services: list of services that directly serve customers
    """
    default_customer_facing = ["frontend", "api-gateway", "api", "web", "mobile-api"]
    facing = set(s.lower() for s in (customer_facing_services or default_customer_facing))

    impacted = blast_radius.get("impacted_services", {})
    source = blast_radius.get("source_service", "")

    # Check if source itself is customer-facing
    source_is_facing = source.lower() in facing

    # Check impacted customer-facing services
    impacted_facing = []
    for service, data in impacted.items():
        if service.lower() in facing:
            impacted_facing.append({
                "service": service,
                "impact_score": data["impact_score"],
                "depth": data["depth"],
            })

    # Calculate customer impact score
    if source_is_facing:
        customer_score = 1.0
    elif impacted_facing:
        customer_score = max(s["impact_score"] for s in impacted_facing)
    else:
        customer_score = 0.1

    # Impact level
    if customer_score >= 0.8:
        level = "severe"
        description = "Direct customer-facing service failure. Users are impacted."
    elif customer_score >= 0.5:
        level = "moderate"
        description = "Indirect customer impact through dependency chain."
    elif customer_score >= 0.2:
        level = "minor"
        description = "Minimal customer impact. Internal services affected."
    else:
        level = "none"
        description = "No customer-facing services impacted."

    return {
        "customer_impact_score": round(customer_score, 3),
        "impact_level": level,
        "description": description,
        "source_is_customer_facing": source_is_facing,
        "impacted_customer_services": impacted_facing,
    }


def calculate_dependency_risk(
    dependency_map: dict,
    criticality_map: dict = None,
) -> list[dict]:
    """Calculate risk scores for all services based on dependency topology.

    Risk factors:
    - Single point of failure (many dependents)
    - High criticality
    - Deep dependency chains
    """
    crit_map = criticality_map or DEFAULT_CRITICALITY

    # Count dependents (in-degree)
    dependent_count = defaultdict(int)
    dependent_confidence = defaultdict(list)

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
                dependent_count[target_name] += 1
                dependent_confidence[target_name].append(confidence)

    # Calculate risk for each service
    risks = []
    max_deps = max(dependent_count.values(), default=1)

    for service, dep_count in dependent_count.items():
        criticality = _get_criticality(service, crit_map)
        avg_confidence = (
            sum(dependent_confidence[service]) / len(dependent_confidence[service])
            if dependent_confidence[service]
            else 0.5
        )

        # Risk score: combination of how many depend on it, how critical it is,
        # and how confident we are in those dependencies
        spof_risk = dep_count / max_deps
        risk_score = (spof_risk * 0.4 + criticality * 0.4 + avg_confidence * 0.2)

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
            "dependent_count": dep_count,
            "criticality": criticality,
            "avg_dependency_confidence": round(avg_confidence, 3),
        })

    return sorted(risks, key=lambda x: x["risk_score"], reverse=True)


def _get_criticality(service: str, crit_map: dict) -> float:
    """Get criticality score for a service. Defaults to 0.5 if unknown."""
    service_lower = service.lower()
    for key, value in crit_map.items():
        if key in service_lower or service_lower in key:
            return value
    return 0.5
