from src.graph.builders.incident_graph import build_graph


def export_mermaid():
    graph = build_graph()
    mermaid = graph.get_graph().draw_mermaid()

    with open("graph.md", "w") as f:
        f.write(f"```mermaid\n{mermaid}\n```")


if __name__ == "__main__":
    export_mermaid()
