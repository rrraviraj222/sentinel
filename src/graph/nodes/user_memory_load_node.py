"""
User Memory Load Node
=======================
Loads per-user memory (defaults, aliases, last environment) at query start.
"""

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.memory.user_context_memory import load_user_memory
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("user_memory_load", fallback={"user_memory_loaded": False})
def user_memory_load_node(state: IncidentState) -> dict:
    user_id = state.get("user_id", "default")
    email = state.get("user_email", "")
    memory = load_user_memory(user_id, email)

    default_env = memory.get("default_environment", {})
    last_env = memory.get("last_environment", {})
    aliases = memory.get("service_aliases", {})

    logger.info(
        f"[USER MEMORY LOADED] user={user_id} email={email} "
        f"default_ns={default_env.get('namespace', '')} "
        f"aliases={len(aliases)}"
    )

    return {
        "user_memory_loaded": True,
        "user_default_region": default_env.get("region", ""),
        "user_default_cluster": default_env.get("cluster", ""),
        "user_default_namespace": default_env.get("namespace", ""),
        "user_last_environment": last_env,
        "user_service_aliases": aliases,
    }
