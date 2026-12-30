import sys
from pathlib import Path
from uuid import uuid4
sys.path.append(str(Path(__file__).resolve().parent.parent))

from src.graph.builders.incident_graph import build_graph


graph = build_graph()

config={
    "configurable":{
        "thread_id": f"incident-test-{uuid4()}"
    }
}


result = graph.invoke(
    {
    "raw_input":"inventory-api latency spike after deployment in production"
    },
    config=config
)

print()
print("=" * 80)
print("FINAL RCA")
print("=" * 80)

if isinstance(result, dict) and result.get("final_markdown"):
    print(result["final_markdown"])
else:
    print(result.get("final_rca") or result.get("final_answer"))

print("=" * 80)

