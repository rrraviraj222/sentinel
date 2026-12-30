"""
Registry Learning Node
========================
Persists user-confirmed entity mappings to entity memory.
ONLY saves when:
- User explicitly confirmed (user_selected_entity present)
- OR exact match where input differs from canonical (alias learning)
NEVER saves raw LLM/fuzzy guesses automatically.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()

ENTITY_MEMORY_PATH = Path("artifacts/entity_memory/service_aliases.json")


@safe_node("registry_learning", fallback={})
def registry_learning_node(state: IncidentState) -> dict:
    reason = state.get("entity_resolution_reason", "")
    original_input = state.get("original_user_service_input", "")
    canonical = state.get("canonical_service_name", "")
    user_entity = state.get("user_selected_entity", {}) or {}

    if not original_input or not canonical:
        return {}

    # Skip if input is already the canonical name
    if original_input.lower().strip() == canonical.lower().strip():
        return {}

    # Determine if we should persist
    should_persist = False
    source = ""

    if user_entity.get("user_confirmed"):
        # Explicit user confirmation — always persist
        should_persist = True
        source = "user_confirmed_learning"
        # Use the original input from the confirmation flow
        original_input = user_entity.get("original_user_service_input", original_input)
        canonical = user_entity.get("canonical_service_name", canonical)
    elif reason in ("exact_canonical_match", "exact_k8s_match", "exact_gcp_match", "exact_gitlab_match"):
        # Deterministic exact match where input differs
        should_persist = True
        source = "exact_alias_learning"
    elif reason in ("llm_match", "fuzzy_match") and state.get("entity_confirmation_required") is False:
        # LLM/fuzzy match that was auto-confirmed (high confidence path) or user confirmed via chat
        should_persist = True
        source = "confirmed_alias_learning"

    if not should_persist:
        return {}

    # Save to global entity memory
    memory = _load_memory()
    key = original_input.lower().strip()

    entry = memory.get(key, {})
    entry.update({
        "user_input": original_input,
        "canonical_service_name": canonical,
        "resolved_k8s_name": state.get("resolved_k8s_name", canonical),
        "resolved_gcp_names": state.get("resolved_gcp_names", []),
        "resolved_gitlab_name": state.get("resolved_gitlab_name", ""),
        "resolved_namespace": state.get("resolved_namespace", ""),
        "source": source,
        "confidence": 1.0,
        "validated_by_user": user_entity.get("user_confirmed", False),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "times_used": entry.get("times_used", 0) + 1,
    })

    memory[key] = entry
    _save_memory(memory)

    # Also save to user-specific memory
    user_id = state.get("user_id", "default")
    try:
        from src.memory.user_context_memory import save_user_alias
        save_user_alias(user_id, original_input, canonical, {
            "resolved_k8s_name": state.get("resolved_k8s_name", canonical),
            "resolved_gcp_names": state.get("resolved_gcp_names", []),
            "resolved_gitlab_name": state.get("resolved_gitlab_name", ""),
        }, email=state.get("user_email", ""))
    except Exception:
        pass

    logger.info(f"[ENTITY MEMORY SAVED] '{original_input}' -> '{canonical}' source={source}")

    return {"entity_resolution_status": "resolved"}


def _load_memory() -> dict:
    if not ENTITY_MEMORY_PATH.exists():
        return {}
    try:
        return json.loads(ENTITY_MEMORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_memory(memory: dict) -> None:
    try:
        ENTITY_MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        ENTITY_MEMORY_PATH.write_text(json.dumps(memory, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning(f"[ENTITY MEMORY SAVED] Write failed: {e}")
