from __future__ import annotations

from collections import defaultdict

from src.incidents.incident_config import (
    get_signal_weights, get_source_weights, get_fusion_config,
)

SIGNAL_WEIGHTS = get_signal_weights()
SOURCE_WEIGHTS = get_source_weights()


# =========================================================
# HELPERS
# =========================================================

def clamp(value: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    return max(minimum, min(value, maximum))


def _get_upstream_services(focus_service: str) -> set[str]:
    """Return services that focus_service calls (outgoing edges)."""
    from src.integrations.knowledge_graph.dependency_core import load_dependency_map
    dep_map = load_dependency_map()
    return {
        e["to"] for e in dep_map.get("edges", [])
        if e.get("from") == focus_service and not e.get("stale")
    }


# =========================================================
# BUILD EVIDENCE MAP
# =========================================================

def build_evidence_map(
    ranked_services: list[dict],
    trace_rankings: list[dict],
    deployment_correlations: list[dict],
    historical_matches: list[dict],
    t0_service: str | None = None,
) -> dict:
    """Build evidence map with P0 + P1 fixes:
    - P0: Deployment causation validation
    - P1: Conflict detection support
    """
    from src.incidents.investigation_fixes import detect_signal_conflicts
    
    evidence: dict[str, dict] = defaultdict(lambda: {
        "service": "",
        "score":   0.0,
        "signals": set(),
        "sources": set(),
        "reasons": [],
    })

    # ── Log / metric signals
    for item in ranked_services:
        svc = item["service"]
        e = evidence[svc]
        e["service"] = svc
        e["sources"].add("logs")
        for signal in item.get("signals", []):
            e["signals"].add(signal)
            e["score"] += SIGNAL_WEIGHTS.get(signal, 0.10) * SOURCE_WEIGHTS["logs"]
            e["reasons"].append(f"log_signal:{signal}")

    # ── Trace root-cause
    for trace in trace_rankings:
        root = trace["analysis"].get("root_cause")
        if not root:
            continue
        svc = root["service"]
        e = evidence[svc]
        e["service"] = svc
        e["sources"].add("trace")
        e["score"] += (root["score"] / 100) * SOURCE_WEIGHTS["trace"]
        e["reasons"].append("trace_root_cause")

    # ── Deployment (P0 fix: validate causation)
    for dep in deployment_correlations:
        svc = dep.get("service", "")
        if not svc:
            continue
        has_signals = svc in evidence and evidence[svc]["signals"]
        is_t0 = svc == t0_service
        if not (has_signals or is_t0):
            continue  # Skip if no evidence
        e = evidence[svc]
        e["service"] = svc
        e["sources"].add("deployment")
        e["score"] += dep.get("confidence", 0.5) * SOURCE_WEIGHTS["deployment"]
        e["reasons"].append("recent_deployment")

    # ── Historical incidents
    for hist in historical_matches:
        root = hist.get("root_cause")
        if not root:
            continue
        e = evidence[root]
        e["service"] = root
        e["sources"].add("historical_incident")
        e["score"] += hist.get("similarity", 0.0) * SOURCE_WEIGHTS["historical_incident"]
        e["reasons"].append("historical_match")

    return evidence


# =========================================================
# GRAPH BOOST
# =========================================================

def apply_graph_boosts(evidence_map: dict, focus_service: str) -> dict:
    upstream = _get_upstream_services(focus_service)
    upstream_boost = get_fusion_config("upstream_boost", 0.25)
    for svc, entry in evidence_map.items():
        if svc in upstream:
            entry["sources"].add("runtime_dependency")
            entry["score"] += upstream_boost * SOURCE_WEIGHTS.get("runtime_dependency", 0.80)
            entry["reasons"].append("upstream_dependency")
    return evidence_map


# =========================================================
# FUSE
# =========================================================

def fuse_evidence(
    ranked_services: list[dict],
    trace_rankings: list[dict],
    deployment_correlations: list[dict],
    historical_matches: list[dict],
    dependency_focus_service: str,
    t0_service: str | None = None,
) -> list[dict]:
    """Fuse evidence with P0 + P1 fixes."""
    evidence_map = build_evidence_map(
        ranked_services=ranked_services,
        trace_rankings=trace_rankings,
        deployment_correlations=deployment_correlations,
        historical_matches=historical_matches,
        t0_service=t0_service,
    )
    evidence_map = apply_graph_boosts(evidence_map, focus_service=dependency_focus_service)

    fused = []
    for svc, entry in evidence_map.items():
        source_bonus = get_fusion_config("source_diversity_bonus", 0.10)
        signal_bonus = get_fusion_config("signal_diversity_bonus", 0.05)
        final_score = clamp(
            entry["score"]
            + len(entry["sources"]) * source_bonus
            + len(entry["signals"]) * signal_bonus
        )
        fused.append({
            "service":          svc,
            "final_confidence": round(final_score, 3),
            "signals":          sorted(entry["signals"]),
            "sources":          sorted(entry["sources"]),
            "reasons":          entry["reasons"],
        })

    return sorted(fused, key=lambda x: x["final_confidence"], reverse=True)


# =========================================================
# FORMATTER
# =========================================================

def format_fused_evidence(fused_results: list[dict]) -> str:
    lines = ["# Cross-Signal Evidence Fusion", ""]

    if not fused_results:
        lines.append("No fused evidence found.")
        return "\n".join(lines)

    for idx, item in enumerate(fused_results, start=1):
        lines += [
            f"## Candidate {idx}",
            "",
            f"- service={item['service']}",
            f"- confidence={item['final_confidence']}",
            f"- signals={', '.join(item['signals']) or 'none'}",
            f"- evidence_sources={', '.join(item['sources'])}",
            f"- reasons={', '.join(item['reasons'])}",
            "",
        ]

    return "\n".join(lines)
