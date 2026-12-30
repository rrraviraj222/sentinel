from collections import defaultdict
from src.storage.causal_graph import load_graph

HIGH_RISK_SIGNALS = {
    "memory_spike",
    "oom",
    "restart_spike",
    "grpc_timeout",
    "latency_spike",
    "error_rate_spike",
}


def predict_next_failures():
    graph = load_graph()
    edges = graph.get("edges", [])

    predictions = defaultdict(float)

    for edge in edges:
        source = edge.get("source", "")
        target = edge.get("target", "")
        weight = edge.get("weight", 1.0)

        for signal in HIGH_RISK_SIGNALS:
            if signal in source:
                predictions[target] += weight

    ranked = sorted(
        predictions.items(),
        key=lambda x: x[1],
        reverse=True,
    )

    return [
        {"target": target, "risk_score": round(score, 2)}
        for target, score in ranked[:10]
    ]
