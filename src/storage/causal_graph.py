import json
from pathlib import Path

BASE = Path("artifacts/causal_graph")
BASE.mkdir(parents=True, exist_ok=True)

GRAPH_FILE = BASE / "causal_edges.json"


def load_graph():
    if GRAPH_FILE.exists():
        with open(GRAPH_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"nodes": {}, "edges": []}


def save_graph(graph):
    with open(GRAPH_FILE, "w", encoding="utf-8") as f:
        json.dump(graph, f, indent=2)


def add_edge(source: str, target: str, relation: str, weight: float = 1.0):
    graph = load_graph()

    graph["nodes"][source] = True
    graph["nodes"][target] = True

    existing = None
    for edge in graph["edges"]:
        if (
            edge["source"] == source
            and edge["target"] == target
            and edge["relation"] == relation
        ):
            existing = edge
            break

    if existing:
        existing["weight"] += weight
    else:
        graph["edges"].append({
            "source": source,
            "target": target,
            "relation": relation,
            "weight": weight,
        })

    save_graph(graph)
