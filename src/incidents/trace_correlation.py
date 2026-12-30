from __future__ import annotations

from collections import defaultdict
from typing import Any

from src.integrations.knowledge_graph.dependency_core import learn_from_runtime_trace


# =========================================================
# NORMALIZE
# =========================================================

def normalize_trace_event(raw: dict[str, Any]) -> dict:
    return {
        "trace_id":      raw.get("trace_id") or raw.get("trace") or "",
        "span_id":       raw.get("span_id") or raw.get("span") or "",
        "parent_span_id": raw.get("parent_span_id") or raw.get("parent_span") or "",
        "service":       raw.get("service") or raw.get("service_name") or "unknown",
        "timestamp":     raw.get("timestamp") or raw.get("time") or "",
        "endpoint":      raw.get("endpoint") or raw.get("path") or "",
        "status_code":   raw.get("status_code") or raw.get("status") or "",
        "latency_ms":    raw.get("latency_ms") or raw.get("duration_ms") or 0,
        "message":       raw.get("message") or "",
    }


# =========================================================
# GROUP / SORT
# =========================================================

def group_by_trace_id(events: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for raw in events:
        event = normalize_trace_event(raw)
        if event["trace_id"]:
            grouped[event["trace_id"]].append(event)
    return grouped


def sort_trace_events(events: list[dict]) -> list[dict]:
    return sorted(events, key=lambda e: e["timestamp"] or "")


# =========================================================
# FLOW + EDGES
# =========================================================

def build_trace_service_flow(events: list[dict]) -> list[str]:
    seen: set[str] = set()
    flow: list[str] = []
    for event in sort_trace_events(events):
        if event["service"] not in seen:
            seen.add(event["service"])
            flow.append(event["service"])
    return flow


def build_trace_edges(flow: list[str]) -> list[dict]:
    return [
        {"source": flow[i], "target": flow[i + 1]}
        for i in range(len(flow) - 1)
    ]


def learn_runtime_topology_from_trace(
    trace_id: str,
    flow: list[str],
    events: list[dict],
) -> list[dict]:
    """Persist each consecutive service pair in the flow to the dependency graph."""
    learned = []
    for i in range(len(flow) - 1):
        source, target = flow[i], flow[i + 1]
        endpoint = next(
            (e.get("endpoint", "") for e in events if e.get("service") == target),
            "",
        )
        edge = learn_from_runtime_trace(
            source_service=source,
            target_service=target,
            endpoint=endpoint or "",
            trace_id=trace_id,
        )
        learned.append({"source": source, "target": target, "confidence": edge.get("confidence", 0.0)})
    return learned


# =========================================================
# ROOT CAUSE DETECTION
# =========================================================

_TRACE_SIGNAL_PRIORITY: dict[str, int] = {
    "oom":                100,
    "out of memory":      100,
    "crash":               95,
    "crashloopbackoff":    95,
    "grpc unavailable":    90,
    "code 14":             90,
    "connection refused":  85,
    "econnrefused":        85,
    "deadline exceeded":   80,
    "timeout":             80,
    "5xx":                 70,
    " 500 ":               70,
    "retry":               50,
    "latency":             40,
    "slow":                35,
}


def detect_trace_root_cause(events: list[dict]) -> dict | None:
    best: dict | None = None
    best_score = -1

    for event in sort_trace_events(events):
        text = (event["message"] or "").lower()
        score = max(
            (weight for keyword, weight in _TRACE_SIGNAL_PRIORITY.items() if keyword in text),
            default=0,
        )
        if score > best_score:
            best_score = score
            best = event

    if not best or best_score <= 0:
        return None

    return {
        "service":   best["service"],
        "timestamp": best["timestamp"],
        "message":   best["message"][:300],
        "score":     best_score,
    }


# =========================================================
# ANALYZE SINGLE TRACE
# =========================================================

def analyze_trace(trace_id: str, events: list[dict]) -> dict:
    ordered = sort_trace_events(events)
    flow = build_trace_service_flow(ordered)
    learned_edges = learn_runtime_topology_from_trace(trace_id=trace_id, flow=flow, events=ordered)
    return {
        "trace_id":      trace_id,
        "service_flow":  flow,
        "edges":         build_trace_edges(flow),
        "root_cause":    detect_trace_root_cause(ordered),
        "event_count":   len(ordered),
        "learned_edges": learned_edges,
    }


# =========================================================
# RANK TRACES
# =========================================================

def rank_traces(grouped_traces: dict[str, list[dict]]) -> list[dict]:
    ranked = []
    for trace_id, events in grouped_traces.items():
        analysis = analyze_trace(trace_id, events)
        root = analysis["root_cause"]
        score = (
            (root["score"] if root else 0)
            + len(analysis["service_flow"]) * 5
            + analysis["event_count"]
        )
        ranked.append({"trace_id": trace_id, "score": score, "analysis": analysis})
    return sorted(ranked, key=lambda x: x["score"], reverse=True)


# =========================================================
# FORMAT
# =========================================================

def format_trace_analysis(trace_events: list[dict]) -> str:
    ranked = rank_traces(group_by_trace_id(trace_events))
    lines = ["# Distributed Trace Correlation", ""]

    if not ranked:
        lines.append("No trace correlation found.")
        return "\n".join(lines)

    for item in ranked[:10]:
        analysis = item["analysis"]
        root = analysis["root_cause"]
        lines += [
            f"## Trace {item['trace_id']}",
            "",
            f"- score={item['score']}",
            f"- services={' -> '.join(analysis['service_flow'])}",
        ]
        if root:
            lines += [
                f"- probable_root={root['service']}",
                f"- root_signal={root['message']}",
            ]
        learned = analysis.get("learned_edges", [])
        if learned:
            lines.append("- learned_runtime_edges:")
            for edge in learned[:10]:
                lines.append(f"  - {edge['source']} -> {edge['target']} confidence={edge['confidence']}")
        lines.append("")

    return "\n".join(lines)


def generate_trace_mermaid(trace_events: list[dict]) -> str:
    ranked = rank_traces(group_by_trace_id(trace_events))
    lines = ["```mermaid", "graph TD"]
    added: set[tuple[str, str]] = set()

    for item in ranked[:5]:
        for edge in item["analysis"]["edges"]:
            key = (edge["source"], edge["target"])
            if key not in added:
                added.add(key)
                lines.append(f"  {edge['source']} --> {edge['target']}")

    lines.append("```")
    return "\n".join(lines)
