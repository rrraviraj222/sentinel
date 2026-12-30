"""
Environment Confirmation Node
================================
Asks user to select namespace/cluster/region when environment can't be resolved.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("environment_confirmation", fallback={"final_markdown": "Please specify the namespace."})
def environment_confirmation_node(state: IncidentState) -> dict:
    available_ns = state.get("available_namespaces", [])
    available_clusters = state.get("available_clusters", [])
    resolved_region = state.get("resolved_region", "")
    resolved_cluster = state.get("resolved_cluster", "")

    logger.info(f"[ENV CONFIRMATION REQUIRED] namespaces={available_ns}")

    unique_ns = sorted(set(available_ns))

    if resolved_region and resolved_cluster and not state.get("resolved_namespace"):
        # Only namespace missing
        lines = [
            "## Select Namespace\n",
            f"Region: `{resolved_region}` | Cluster: `{resolved_cluster}`\n",
            "Available namespaces:\n",
        ]
        for i, ns in enumerate(unique_ns, 1):
            lines.append(f"{i}. `{ns}`")
        lines.append("\nWhich namespace? Reply with the number or name.")
    else:
        # Full environment selection
        lines = [
            "## Select Environment\n",
            "I need to know which environment to target.\n",
            "Available namespaces:\n",
        ]
        for i, ns in enumerate(unique_ns, 1):
            lines.append(f"{i}. `{ns}`")
        lines.append("\nWhich namespace? Reply with the number or name.")

    return {
        "final_markdown": markdown,
        "final_answer": markdown,
        "environment_confirmation_required": True,
    }
