import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from src.graph.builders.chat_graph import build_chat_graph


def main():
    graph = build_chat_graph()

    state = {
        "chat_history": [],
    }

    print()
    print("=" * 80)
    print("RCA CHAT MODE")
    print("=" * 80)

    while True:
        user = input("\nYou: ").strip()

        if user.lower() in ("exit", "quit"):
            break

        state["raw_input"] = user

        result = graph.invoke(state)
        state.update(result)

        response = result.get("final_markdown")

        print()
        print("Assistant:")
        print()

        if response:
            print(response)
        else:
            print(result)

        state.setdefault("chat_history", []).append(
            {"role": "user", "content": user}
        )
        state["chat_history"].append(
            {"role": "assistant", "content": response or str(result)}
        )


if __name__ == "__main__":
    main()
