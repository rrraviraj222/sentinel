"""
Dependency-Chain Pivot
=======================
Input:
    t0_candidate    — output of intelligence/t0/detector.py
    ranked_evidence — output of ranker.py
    timeline        — output of builder.py
    agent_findings  — list of AgentFinding dicts
    dependency_map  — dict with "edges" list (from dependency_core.load_dependency_map)
                      Pass None to auto-load from disk.

Output:
{
    "root_service":     str,
    "reported_service": str,
    "causal_chain":     list[dict],   # ordered: reported → ... → root
    "pivot_count":      int,
    "reason":           str,
    "confidence":       "low" | "medium" | "high",
}

Logic:
1. Start with reported_service (from t0_candidate or parsed_input).
2. Build a signal-score map: service → max signal rank from ranked_evidence.
3. Walk upstream dependency edges (services that the current service calls).
4. If an upstream service has a stronger root-cause signal, pivot to it.
5. Stop when: max pivots reached | no stronger signal | service not in dep map
   | confidence would drop below medium.
6. Build causal_chain with role labels and signal summaries.
7. Produce a human-readable reason string.

Stop conditions (per TODO spec):
- max_pivots = 3
- no stronger root-cause signal found in any neighbor
- service not in dependency map
- confidence drops below medium
"""
from __future__ import annotations

_MAX_PIVOTS = 3

# Signal rank: higher = stronger root-cause candidate
# Loaded from centralized config for consistency across the pipeline.
from src.incidents.incident_config import get_signal_weights, SYMPTOM_SIGNALS

def _build_signal_rank() -> dict[str, int]:
    """Convert signal weights (0.0-1.0) to integer ranks (0-10) for pivot scoring."""
    weights = get_signal_weights()
    return {sig: int(w * 10) for sig, w in weights.items()}

_SIGNAL_RANK: dict[str, int] = _build_signal_rank()

# Signals that are symptoms — never pivot TO a service that only has these
_SYMPTOM_SIGNALS = SYMPTOM_SIGNALS

# Summary keywords that indicate a strong root-cause signal in evidence
_ROOT_KEYWORDS = [
    "oomkilled", "out of memory", "exit code 137",
    "crashloopbackoff", "crash loop", "restart spike",
    "connection refused", "econnrefused",
    "deployment", "config change", "feature flag",
    "consumer disconnected", "consumer died",
]


# ── Public API ────────────────────────────────────────────────────────────────

def pivot(
    t0_candidate: dict,
    ranked_evidence: list[dict],
    timeline: list[dict],
    agent_findings: list[dict] | None = None,
    dependency_map: dict | None = None,
    dependency_context: "DependencyContext | None" = None,  # type: ignore[name-defined]
) -> dict:
    """
    Walk the dependency chain to find the true root-cause service.

    dependency_context: optional DependencyContext from service_intelligence.
    When provided, pivots are constrained to known critical paths unless
    strong evidence (score >= 8) points to an off-path service.

    Returns the TODO spec output contract dict.
    """
    reported_service = (
        t0_candidate.get("t0_service")
        or ""
    )

    if not reported_service:
        return _no_pivot(reported_service, "No reported service in T0 candidate.")

    # Load dependency edges
    edges = _load_edges(dependency_map)
    if not edges:
        return _no_pivot(reported_service, "Dependency map is empty or unavailable.")

    # Build service → signal score map from ranked evidence
    service_scores = _build_service_scores(ranked_evidence, agent_findings or [])

    reported_score = service_scores.get(reported_service, 0)
    reported_signals = _get_service_signals(reported_service, ranked_evidence)

    causal_chain: list[dict] = [{
        "service":  reported_service,
        "score":    reported_score,
        "signals":  reported_signals,
        "role":     "reported",
        "summary":  _best_summary(reported_service, ranked_evidence),
    }]

    current = reported_service
    current_score = reported_score
    pivot_count = 0
    stop_reason = ""

    while pivot_count < _MAX_PIVOTS:
        # Find upstream services (services that current calls — potential root causes)
        upstream = _get_upstream(current, edges)

        if not upstream:
            stop_reason = f"no upstream dependencies for {current}"
            break

        # Constrain to known critical path unless strong off-path evidence exists
        if dependency_context is not None:
            upstream = _constrain_to_known_path(
                upstream, dependency_context, service_scores
            )
            if not upstream:
                stop_reason = f"no upstream services on known critical path for {current}"
                break

        # Find the upstream service with the strongest root-cause signal
        best_svc, best_score, best_signals = _find_strongest_upstream(
            upstream, service_scores, current_score
        )

        if best_svc is None:
            stop_reason = f"no stronger root-cause signal found upstream of {current}"
            break

        # Stop if the best candidate only has symptom signals
        if all(s in _SYMPTOM_SIGNALS for s in best_signals):
            stop_reason = f"{best_svc} only has symptom signals — not a root cause"
            break

        causal_chain.append({
            "service":  best_svc,
            "score":    best_score,
            "signals":  best_signals,
            "role":     "upstream",
            "summary":  _best_summary(best_svc, ranked_evidence),
        })

        current = best_svc
        current_score = best_score
        pivot_count += 1

    root_service = causal_chain[-1]["service"]
    pivoted = len(causal_chain) > 1

    confidence = _score_confidence(
        causal_chain, ranked_evidence, agent_findings or [], pivoted
    )

    # Boost confidence when pivot stayed on known critical path
    if pivoted and dependency_context is not None:
        root = causal_chain[-1]["service"]
        if dependency_context.is_on_known_path(root):
            confidence = _upgrade_confidence(confidence)

    # Stop if confidence dropped below medium after pivot
    if pivoted and confidence == "low":
        # Revert to reported service
        causal_chain = causal_chain[:1]
        root_service = reported_service
        pivot_count = 0
        confidence = "low"
        stop_reason = "confidence too low after pivot — reverting to reported service"

    reason = _build_reason(causal_chain, stop_reason, t0_candidate)

    return {
        "root_service":     root_service,
        "reported_service": reported_service,
        "causal_chain":     causal_chain,
        "pivot_count":      pivot_count,
        "reason":           reason,
        "confidence":       confidence,
    }


# ── Signal scoring ────────────────────────────────────────────────────────────

def _build_service_scores(
    ranked_evidence: list[dict],
    agent_findings: list[dict],
) -> dict[str, int]:
    """
    Build service → max signal rank score from ranked evidence + agent findings.
    """
    scores: dict[str, int] = {}

    for ev in ranked_evidence:
        svc = ev.get("service") or ""
        if not svc:
            continue
        sig = (ev.get("signal_type") or ev.get("signal") or "unknown").lower()
        summary = (ev.get("summary") or ev.get("description") or "").lower()

        # Boost score if summary contains root-cause keywords
        base = _SIGNAL_RANK.get(sig, 0)
        if any(kw in summary for kw in _ROOT_KEYWORDS):
            base = max(base, 7)

        scores[svc] = max(scores.get(svc, 0), base)

    # Also score from agent_findings suspected_root_cause
    for finding in agent_findings:
        rc = (finding.get("suspected_root_cause") or "").lower()
        for svc in scores:
            if svc.lower() in rc:
                scores[svc] = max(scores[svc], 6)

    return scores


def _get_service_signals(service: str, ranked_evidence: list[dict]) -> list[str]:
    """Return unique signal types for a service from ranked evidence."""
    seen: set[str] = set()
    signals: list[str] = []
    for ev in ranked_evidence:
        if ev.get("service") == service:
            sig = (ev.get("signal_type") or ev.get("signal") or "unknown").lower()
            if sig not in seen:
                seen.add(sig)
                signals.append(sig)
    return signals


def _best_summary(service: str, ranked_evidence: list[dict]) -> str:
    """Return the highest-ranked evidence summary for a service."""
    for ev in ranked_evidence:  # already sorted desc by rank_score
        if ev.get("service") == service:
            return (ev.get("summary") or ev.get("description") or "")[:120]
    return ""


# ── Dependency graph traversal ────────────────────────────────────────────────

def _get_upstream(service: str, edges: list[dict]) -> list[str]:
    """
    Return services that `service` calls (outgoing edges from service).
    These are potential root causes — if they fail, service fails.
    """
    return [
        e["to"] for e in edges
        if e.get("from") == service
        and not e.get("stale")
        and e.get("to")
    ]


def _find_strongest_upstream(
    upstream: list[str],
    service_scores: dict[str, int],
    current_score: int,
) -> tuple[str | None, int, list[str]]:
    """
    Among upstream services, find the one with the strongest root-cause signal
    that beats the current score.

    Returns (best_service, best_score, best_signals) or (None, 0, []).
    """
    best_svc: str | None = None
    best_score = current_score  # must beat current to pivot

    for svc in upstream:
        score = service_scores.get(svc, 0)
        if score > best_score:
            best_score = score
            best_svc = svc

    if best_svc is None:
        return None, 0, []

    # Deduplicate upstream list to avoid returning same service twice
    seen = set()
    unique_upstream = []
    for svc in upstream:
        if svc not in seen:
            seen.add(svc)
            unique_upstream.append(svc)

    return best_svc, best_score, [best_svc]


# ── Confidence scoring ────────────────────────────────────────────────────────

def _score_confidence(
    causal_chain: list[dict],
    ranked_evidence: list[dict],
    agent_findings: list[dict],
    pivoted: bool,
) -> str:
    """
    Score confidence of the pivot result.

    High: root service has strong root-cause signal + corroborating evidence
    Medium: root service has some signal + at least one pivot
    Low: no pivot or only symptom signals
    """
    if not causal_chain:
        return "low"

    root = causal_chain[-1]
    root_score = root.get("score", 0)
    root_signals = root.get("signals", [])

    # Strong root-cause signals
    if root_score >= 8:  # oom or restart
        base = 0.80
    elif root_score >= 7:  # deployment or config
        base = 0.65
    elif root_score >= 5:  # dependency
        base = 0.50
    else:
        base = 0.30

    # Boost: pivot happened (we found a stronger upstream cause)
    if pivoted:
        base += 0.10

    # Boost: multiple evidence items for root service
    root_svc = root["service"]
    root_ev_count = sum(1 for ev in ranked_evidence if ev.get("service") == root_svc)
    if root_ev_count >= 3:
        base += 0.10
    elif root_ev_count >= 2:
        base += 0.05

    # Boost: agent findings agree on root service
    for finding in agent_findings:
        rc = (finding.get("suspected_root_cause") or "").lower()
        if root_svc.lower() in rc:
            base += 0.08
            break

    base = max(0.0, min(1.0, base))

    if base >= 0.70:
        return "high"
    if base >= 0.45:
        return "medium"
    return "low"


# ── Reason builder ────────────────────────────────────────────────────────────

def _build_reason(
    causal_chain: list[dict],
    stop_reason: str,
    t0_candidate: dict,
) -> str:
    """
    Build a human-readable explanation of the pivot result.

    Example:
    "schedulering-service 503 → inventory-api timeout → catalog-api OOMKilled.
     Root cause identified as catalog-api after 2 pivots."
    """
    if not causal_chain:
        return "No causal chain built."

    if len(causal_chain) == 1:
        svc = causal_chain[0]["service"]
        summary = causal_chain[0].get("summary") or t0_candidate.get("t0_signal") or ""
        return f"No upstream pivot found. Reported service {svc} is the root cause candidate. {summary}"[:300]

    # Build chain description
    parts = []
    for item in causal_chain:
        svc = item["service"]
        summary = item.get("summary") or ", ".join(item.get("signals", []))
        parts.append(f"{svc} [{summary[:60]}]")

    chain_str = " → ".join(parts)
    root = causal_chain[-1]["service"]
    pivot_count = len(causal_chain) - 1

    reason = f"{chain_str}. Root cause identified as {root} after {pivot_count} pivot(s)."

    if stop_reason:
        reason += f" Stopped because: {stop_reason}."

    return reason[:500]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _load_edges(dependency_map: dict | None) -> list[dict]:
    """Load dependency edges from provided map or from the service registry."""
    if dependency_map is not None:
        return dependency_map.get("edges") or []
    
    # Single source of truth: service registry
    try:
        from pathlib import Path
        import json
        registry_path = Path(__file__).resolve().parents[3] / "data" / "service_registry.json"
        if registry_path.exists():
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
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
                            "stale": False,
                            "confidence": dep.get("confidence", 0.5),
                        })
            if edges:
                return edges
    except Exception:
        pass
    
    return []


def _no_pivot(reported_service: str, reason: str) -> dict:
    return {
        "root_service":     reported_service or "",
        "reported_service": reported_service or "",
        "causal_chain":     [{
            "service": reported_service,
            "score":   0,
            "signals": [],
            "role":    "reported",
            "summary": "",
        }] if reported_service else [],
        "pivot_count":  0,
        "reason":       reason,
        "confidence":   "low",
    }


def _constrain_to_known_path(
    upstream: list[str],
    dependency_context: object,
    service_scores: dict[str, int],
) -> list[str]:
    """
    Filter upstream candidates to those on the known critical path.

    Exception: if an off-path service has a very strong signal (score >= 8),
    include it anyway — strong evidence overrides topology constraints.
    """
    _STRONG_SIGNAL_OVERRIDE = 8  # oom or restart score

    on_path = [
        svc for svc in upstream
        if getattr(dependency_context, "is_on_known_path", lambda _: False)(svc)
    ]
    off_path_strong = [
        svc for svc in upstream
        if svc not in on_path
        and service_scores.get(svc, 0) >= _STRONG_SIGNAL_OVERRIDE
    ]

    return on_path + off_path_strong


def _upgrade_confidence(confidence: str) -> str:
    """Upgrade confidence by one level (low→medium, medium→high)."""
    if confidence == "low":
        return "medium"
    if confidence == "medium":
        return "high"
    return confidence
