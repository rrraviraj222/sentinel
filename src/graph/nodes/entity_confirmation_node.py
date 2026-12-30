"""
Entity Confirmation Node
==========================
When entity is ambiguous/missing, formats a confirmation message for the user.
Asks for per-domain names (K8s, GitLab, GCP) so we can build the full mapping.
Does NOT execute agents. Returns END with a question.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("entity_confirmation", fallback={"final_markdown": "Could not resolve service. Please specify the service name."})
def entity_confirmation_node(state: IncidentState) -> dict:
    original_input = state.get("original_user_service_input", "")
    candidates = state.get("entity_candidates", []) or []
    status = state.get("entity_resolution_status", "missing")
    reason = state.get("entity_resolution_reason", "")
    canonical = state.get("canonical_service_name", "")
    confidence = state.get("entity_resolution_confidence", 0.0)
    repo_slug = state.get("repo_slug", "")
    repo_url = state.get("repo_url", "")

    logger.info(f"[ENTITY CONFIRMATION REQUIRED] input='{original_input}' status={status} reason={reason} candidates={len(candidates)}")

    if candidates:
        lines = [
            f"## Service Not Found\n",
            f"I couldn't find **\"{original_input}\"** in the registry.\n",
            f"Here are the closest matches:\n",
        ]
        for i, c in enumerate(candidates[:5], 1):
            sim = c.get("similarity", 0.0)
            conf_str = f"{sim:.0%}" if sim else ""
            k8s = c.get("k8s_name", "")
            k8s_str = f" · k8s: `{k8s}`" if k8s and k8s != c["canonical"] else ""
            lines.append(f"{i}. `{c['canonical']}`{k8s_str} — confidence: {conf_str}")
        if repo_slug:
            lines.append(f"\nOr reply **yes** to investigate repo `{repo_slug}` from your GitLab link.")
        else:
            lines.append(f"\nReply with the number or exact service name to continue.")
        markdown = "\n".join(lines)
    elif repo_slug:
        # Repo available but not in registry — ask to confirm repo investigation
        markdown = (
            f"I couldn't find an exact service registry match for **\"{original_input}\"**, "
            f"but I found repo `{repo_slug}` from your GitLab link.\n\n"
            f"I'll investigate using repo/code context and try to map it to runtime service names.\n\n"
            f"Should I proceed with `{repo_slug}`? Reply **yes** to continue."
        )
    elif canonical:
        markdown = (
            f"## Confirm Service\n\n"
            f"For **\"{original_input}\"**, I found: `{canonical}` "
            f"(confidence: {confidence:.0%}, source: {reason})\n\n"
            f"Is this correct? Reply **yes** to continue or provide the correct service name."
        )
    else:
        markdown = (
            f"## Service Not Found\n\n"
            f"I couldn't find **\"{original_input}\"** in any registry.\n\n"
            f"Please provide the service name as it appears in your systems:\n\n"
            f"- **Kubernetes** (deployment/pod name): e.g. `order-service`\n"
            f"- **GitLab** (repo name): e.g. `planoutcomereporting`\n"
            f"- **GCP/Prometheus** (metric label): e.g. `order-service-api`\n\n"
            f"You can provide just the K8s name and I'll resolve the rest, "
            f"or provide all names separated by commas."
        )

    return {
        "final_markdown": markdown,
        "final_answer": markdown,
        "entity_confirmation_required": True,
    }
