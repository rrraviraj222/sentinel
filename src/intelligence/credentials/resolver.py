"""
Credential Resolver — Single source of truth for all credential discovery.
===========================================================================
Call resolve_credential(service, namespace, cred_type) for ANY credential:
  RabbitMQ, database, Redis, external APIs, Vault — anything.

ZERO hardcoded env var patterns. Uses LLM to analyze the deployment spec
once, caches the binding, then extracts the actual value on every call.

Discovery order:
  1. Cache hit → extract value using cached binding (instant)
  2. K8s fast path → ConfigMap named after service → LLM identifies the section
  3. K8s full path → dump deployment spec → LLM identifies where creds live
  4. Source code fallback → GitLab + LLM (handles Vault, custom patterns)
  5. Cache the binding for next time (never calls LLM again for this service+type)

Cache stores ONLY "where to look" mappings, never actual credential values.
"""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.common.logger import get_logger

logger = get_logger()

_CACHE_FILE = Path("cache/credential_bindings.json")
_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)

# Component types most likely to have messaging config (for deployment ordering)
_CONSUMER_TYPES = ("worker", "compute", "outbox", "consumer", "subscriber", "processor")

# Source code search queries for LLM fallback
_CODE_SEARCH_QUERIES: dict[str, str] = {
    "rabbitmq": "RabbitMQ OR MassTransit OR brokerSettings OR AMQP OR IMessageBus OR IBusControl",
    "database": "ConnectionString OR DbContext OR NpgsqlConnection OR SqlConnection OR DbSettings",
    "redis": "Redis OR IDistributedCache OR StackExchange.Redis OR REDIS_URL",
    "vault": "HashiCorp OR IVaultClient OR VaultSharp OR VAULT_ADDR OR aws secretsmanager",
}


# ── Cache ─────────────────────────────────────────────────────────────────────

def _load_cache() -> dict:
    if not _CACHE_FILE.exists():
        return {}
    try:
        return json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(data: dict) -> None:
    _CACHE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _cache_key(service_name: str, namespace: str) -> str:
    return f"{namespace}/{service_name}"


def get_cached_binding(service_name: str, namespace: str, cred_type: str) -> dict | None:
    cache = _load_cache()
    entry = cache.get(_cache_key(service_name, namespace))
    if not entry:
        return None
    binding = (entry.get("bindings") or {}).get(cred_type)
    if binding:
        logger.info(f"[cred_resolver] cache HIT: '{service_name}/{cred_type}' source='{binding.get('source')}'")
    return binding


def save_binding(service_name: str, namespace: str, cred_type: str, binding: dict, discovered_from: str = "") -> None:
    cache = _load_cache()
    key = _cache_key(service_name, namespace)
    if key not in cache:
        cache[key] = {"service": service_name, "namespace": namespace, "bindings": {}}
    cache[key]["bindings"][cred_type] = binding
    cache[key]["discovered_at"] = datetime.now(timezone.utc).isoformat()
    if discovered_from:
        cache[key]["discovered_from"] = discovered_from
    _save_cache(cache)
    logger.info(f"[cred_resolver] cached: '{service_name}/{cred_type}' source='{binding.get('source')}'")


def invalidate_cache(service_name: str = "", namespace: str = "") -> None:
    """Clear cache entries. No args = clear all."""
    if not service_name:
        _CACHE_FILE.unlink(missing_ok=True)
        logger.info("[cred_resolver] cache cleared entirely")
        return
    cache = _load_cache()
    key = _cache_key(service_name, namespace)
    if key in cache:
        del cache[key]
        _save_cache(cache)
        logger.info(f"[cred_resolver] cache cleared for '{key}'")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _mask_cred(value: str) -> str:
    if not value:
        return "<empty>"
    if len(value) <= 4:
        return "****"
    return value[:2] + "****" + value[-2:]


def _parse_url(url: str) -> dict:
    """Parse any connection URL: amqp[s]://, postgresql://, redis[s]://, etc."""
    m = re.match(r"(\w+)://(?:([^:@]+)(?::([^@]*))?@)?([^/:]+)(?::(\d+))?(?:/(.*))?$", url.strip())
    if not m:
        return {}
    scheme = m.group(1)
    return {
        "scheme": scheme, "user": m.group(2) or "", "pass": m.group(3) or "",
        "host": m.group(4) or "", "port": m.group(5) or "",
        "path": m.group(6) or "", "use_tls": scheme.endswith("s"),
    }


def _mgmt_port_for(amqp_port: str | int = "", is_aws: bool = False, is_https: bool = False) -> str:
    """RabbitMQ management API port."""
    if is_aws or is_https:
        return "443"
    if str(amqp_port) == "5671":
        return "443"
    return "15672"


# ── LLM: Analyze deployment spec ─────────────────────────────────────────────

def _llm_find_creds_in_spec(spec_dump: str, cred_type: str, service_name: str) -> dict | None:
    """
    Give the LLM the raw deployment spec and ask it to identify
    which env var / configmap / secret holds the requested credential.
    Returns a binding dict describing WHERE the creds are.
    """
    from src.core.llm import get_chat_llm

    prompt = f"""You are analyzing a Kubernetes deployment spec to find {cred_type} credentials.

Service: {service_name}
Credential needed: {cred_type}

Here is the deployment spec (env vars, volumes, configmaps, secrets):
{spec_dump[:8000]}

Identify WHERE the {cred_type} credentials are stored. Return a JSON object:

If credentials are in plain env vars:
{{"source": "env", "host_var": "<ENV_VAR_NAME>", "user_var": "<ENV_VAR_NAME or null>", "pass_var": "<ENV_VAR_NAME or null>", "port_var": "<ENV_VAR_NAME or null>", "is_url": true/false}}

If credentials are in a secret-backed env var:
{{"source": "secret_env", "env_var": "<ENV_VAR_NAME>", "secret_name": "<SECRET_NAME>", "secret_key": "<KEY>", "is_url": true/false}}

If credentials are in a mounted ConfigMap JSON file:
{{"source": "configmap", "configmap_name": "<NAME>", "file_key": "<filename.json>", "json_path": "<dotted.path.to.section>"}}

If credentials are in a mounted Secret volume:
{{"source": "secret_volume", "secret_name": "<NAME>", "data_key": "<KEY>"}}

If you cannot find {cred_type} credentials in this spec:
{{"source": "not_found"}}

Return ONLY the JSON object, nothing else."""

    try:
        llm = get_chat_llm()
        response = llm.invoke(prompt)
        text = response.content.strip()
        if "```" in text:
            text = text.split("```")[1].strip()
            if text.startswith("json"):
                text = text[4:].strip()
        binding = json.loads(text)
        if binding.get("source") == "not_found":
            return None
        logger.info(f"[cred_resolver] LLM identified binding: {binding.get('source')} for '{service_name}/{cred_type}'")
        return binding
    except Exception as e:
        logger.warning(f"[cred_resolver] LLM spec analysis failed: {e}")
        return None


def _redact_json_values(obj: Any, depth: int = 0) -> Any:
    """Recursively redact values in a JSON object, keeping only keys and structure."""
    if depth > 5:
        return "<...>"
    if isinstance(obj, dict):
        return {k: _redact_json_values(v, depth + 1) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_redact_json_values(v, depth + 1) for v in obj[:3]]  # max 3 items
    elif isinstance(obj, str):
        if "://" in obj:
            return f"<{obj.split('://')[0]}:// URL>"
        if len(obj) > 30:
            return "<string>"
        # Short strings that look like field names / non-sensitive config are fine
        # But mask anything that looks like a credential
        if any(c in obj for c in ['@', '=']) or len(obj) > 20:
            return "<string>"
        return obj  # keep short non-sensitive values like "true", "5671", "production"
    elif isinstance(obj, (int, float, bool)):
        return obj
    return "<value>"


def _llm_find_creds_in_configmap(cm_data: dict, cred_type: str, service_name: str) -> dict | None:
    """Give the LLM the ConfigMap STRUCTURE (keys and field names, not secret values) to find creds."""
    from src.core.llm import get_chat_llm

    # Parse JSON files and redact all values — LLM sees only keys/structure
    redacted_content = {}
    for key, val in cm_data.items():
        if key.endswith(".json") and val.strip().startswith("{"):
            try:
                parsed = json.loads(val)
                redacted_content[key] = _redact_json_values(parsed)
            except Exception:
                continue
    if not redacted_content:
        return None

    prompt = f"""You are analyzing a Kubernetes ConfigMap to find {cred_type} credentials.

Service: {service_name}
Credential needed: {cred_type}

ConfigMap structure (values redacted, only keys/structure shown):
{json.dumps(redacted_content, indent=2)[:8000]}

Identify the section that contains {cred_type} connection details (host, port, user, password, etc).
Return a JSON object:

{{"source": "configmap_section", "file_key": "<filename.json>", "json_path": "<dotted.path.to.section>", "fields": {{"host": "<field_name>", "port": "<field_name>", "user": "<field_name>", "pass": "<field_name>", "extra": {{"<any_other_relevant_field>": "<field_name>"}}}}}}

If no {cred_type} credentials found: {{"source": "not_found"}}

Return ONLY the JSON object."""

    try:
        llm = get_chat_llm()
        response = llm.invoke(prompt)
        text = response.content.strip()
        if "```" in text:
            text = text.split("```")[1].strip()
            if text.startswith("json"):
                text = text[4:].strip()
        binding = json.loads(text)
        if binding.get("source") == "not_found":
            return None
        return binding
    except Exception as e:
        logger.warning(f"[cred_resolver] LLM configmap analysis failed: {e}")
        return None


# ── K8s spec extraction ───────────────────────────────────────────────────────

def _dump_deployment_spec(deployment, namespace: str) -> str:
    """Dump deployment STRUCTURE (names only, no values) for LLM analysis."""
    lines = [f"Deployment: {deployment.metadata.name}"]
    for container in deployment.spec.template.spec.containers:
        lines.append(f"\nContainer: {container.name}")
        lines.append("  Env vars:")
        for env in (container.env or []):
            if env.value:
                # Send only the name + hint about format, NEVER the actual value
                val = env.value
                if "://" in val:
                    scheme = val.split("://")[0]
                    lines.append(f"    {env.name} = <{scheme}:// URL>")
                else:
                    lines.append(f"    {env.name} = <plain value>")
            elif env.value_from:
                if env.value_from.secret_key_ref:
                    lines.append(f"    {env.name} = <from secret:{env.value_from.secret_key_ref.name}/{env.value_from.secret_key_ref.key}>")
                elif env.value_from.config_map_key_ref:
                    lines.append(f"    {env.name} = <from configmap:{env.value_from.config_map_key_ref.name}/{env.value_from.config_map_key_ref.key}>")
        lines.append("  Volume mounts:")
        for vm in (container.volume_mounts or []):
            lines.append(f"    {vm.mount_path} (name={vm.name})")

    lines.append("\nVolumes:")
    for vol in (deployment.spec.template.spec.volumes or []):
        if vol.config_map:
            lines.append(f"  {vol.name} -> ConfigMap:{vol.config_map.name}")
        elif vol.secret:
            lines.append(f"  {vol.name} -> Secret:{vol.secret.secret_name}")
        elif vol.projected:
            lines.append(f"  {vol.name} -> Projected")
    return "\n".join(lines)


def _extract_value_using_binding(binding: dict, deployment, namespace: str) -> dict | None:
    """Given a binding from LLM, extract the actual credential values from K8s."""
    from src.integrations.kubernetes.kubernetes import _get_core, _ns
    core = _get_core()
    ns = _ns(namespace)
    source = binding.get("source", "")

    if source == "env":
        # Extract from plain env vars
        env_values = _collect_env_vars(deployment)
        host_var = binding.get("host_var", "")
        host = env_values.get(host_var, "")
        if not host:
            return None
        if binding.get("is_url"):
            return _normalize_parsed_url(_parse_url(host), binding)
        user_var = binding.get("user_var") or ""
        pass_var = binding.get("pass_var") or ""
        port_var = binding.get("port_var") or ""
        return {"host": host, "user": env_values.get(user_var, ""),
                "password": env_values.get(pass_var, ""), "port": env_values.get(port_var, "")}

    elif source == "secret_env":
        # Extract from a secret-backed env var
        secret_name = binding.get("secret_name", "")
        secret_key = binding.get("secret_key", "")
        try:
            secret = core.read_namespaced_secret(name=secret_name, namespace=ns)
            raw = (secret.data or {}).get(secret_key, "")
            if not raw:
                return None
            decoded = base64.b64decode(raw).decode("utf-8", errors="ignore")
            if binding.get("is_url"):
                return _normalize_parsed_url(_parse_url(decoded), binding)
            return {"value": decoded}
        except Exception:
            return None

    elif source == "configmap":
        # Extract from a mounted ConfigMap JSON file
        cm_name = binding.get("configmap_name", "")
        file_key = binding.get("file_key", "")
        json_path = binding.get("json_path", "")
        try:
            cm = core.read_namespaced_config_map(name=cm_name, namespace=ns)
            content = (cm.data or {}).get(file_key, "")
            if not content:
                return None
            parsed = json.loads(content)
            for part in json_path.split("."):
                if part and isinstance(parsed, dict):
                    parsed = parsed.get(part, {})
            if isinstance(parsed, dict):
                return parsed  # raw section — caller normalizes
            elif isinstance(parsed, str):
                p = _parse_url(parsed)
                return _normalize_parsed_url(p, binding) if p.get("host") else {"value": parsed}
        except Exception:
            return None

    elif source == "configmap_section":
        # Binding from _llm_find_creds_in_configmap (fast path)
        cm_name = binding.get("configmap_name", "")
        file_key = binding.get("file_key", "")
        json_path = binding.get("json_path", "")
        fields = binding.get("fields", {})
        try:
            cm = core.read_namespaced_config_map(name=cm_name, namespace=ns)
            content = (cm.data or {}).get(file_key, "")
            if not content:
                return None
            parsed = json.loads(content)
            for part in json_path.split("."):
                if part and isinstance(parsed, dict):
                    parsed = parsed.get(part, {})
            if not isinstance(parsed, dict):
                return None
            # Map fields
            result = {}
            for our_key, their_key in fields.items():
                if our_key == "extra" and isinstance(their_key, dict):
                    for ek, ev in their_key.items():
                        if ev in parsed:
                            result[ek] = parsed[ev]
                elif their_key and their_key in parsed:
                    result[our_key] = parsed[their_key]
            return result if result.get("host") else None
        except Exception:
            return None

    elif source == "secret_volume":
        secret_name = binding.get("secret_name", "")
        data_key = binding.get("data_key", "")
        try:
            secret = core.read_namespaced_secret(name=secret_name, namespace=ns)
            raw = (secret.data or {}).get(data_key, "")
            if not raw:
                return None
            decoded = base64.b64decode(raw).decode("utf-8", errors="ignore")
            p = _parse_url(decoded)
            if p.get("host"):
                return _normalize_parsed_url(p, binding)
            if decoded.strip().startswith("{"):
                return json.loads(decoded)
            return {"value": decoded}
        except Exception:
            return None

    return None


def _collect_env_vars(deployment) -> dict[str, str]:
    """Collect all plain-value env vars from a deployment."""
    env_values: dict[str, str] = {}
    for container in deployment.spec.template.spec.containers:
        for env in (container.env or []):
            if env.value:
                env_values[env.name] = env.value
    return env_values


def _normalize_parsed_url(parsed: dict, binding: dict) -> dict | None:
    """Convert a parsed URL to a normalized credential dict."""
    if not parsed.get("host"):
        return None
    return {
        "host": parsed["host"], "port": parsed.get("port", ""),
        "user": parsed.get("user", ""), "password": parsed.get("pass", ""),
        "path": parsed.get("path", ""), "use_tls": parsed.get("use_tls", False),
    }


def _normalize_rabbitmq_result(result: dict) -> dict:
    """Normalize any raw result into the standard rabbitmq connection dict."""
    host = result.get("host") or result.get("Host") or ""
    if not host:
        return {}
    # Determine port
    raw_port = str(result.get("port") or result.get("Port") or "")
    use_tls = result.get("use_tls", False) or result.get("aws", False) or raw_port == "5671"
    mgmt_port = _mgmt_port_for(raw_port, is_aws=result.get("aws", False), is_https=use_tls)
    user = result.get("user") or result.get("username") or result.get("Username") or "guest"
    password = result.get("password") or result.get("pass") or result.get("Password") or ""
    vhost = result.get("path") or result.get("vhost") or result.get("virtualHost") or result.get("VirtualHost") or "/"
    return {"host": host, "port": mgmt_port, "user": user, "password": password, "vhost": vhost, "use_https": use_tls}


def _normalize_database_result(result: dict) -> dict:
    """Normalize any raw result into standard database connection dict."""
    host = result.get("host") or result.get("Host") or result.get("Server") or ""
    if not host:
        # Check if there's a connection string value
        for v in result.values():
            if isinstance(v, str) and ("Host=" in v or "Server=" in v or "postgresql://" in v):
                p = _parse_url(v) if "://" in v else {}
                if p.get("host"):
                    return {"host": p["host"], "port": p.get("port") or "5432",
                            "user": p.get("user", ""), "password": p.get("pass", ""),
                            "database": p.get("path", "").split("?")[0]}
        return {}
    return {"host": host, "port": str(result.get("port") or result.get("Port") or "5432"),
            "user": result.get("user") or result.get("username") or result.get("Username") or "",
            "password": result.get("password") or result.get("pass") or result.get("Password") or "",
            "database": result.get("database") or result.get("Database") or result.get("path") or ""}


def _normalize_redis_result(result: dict) -> dict:
    host = result.get("host") or result.get("Host") or result.get("endpoint") or ""
    if not host:
        return {}
    return {"host": host, "port": str(result.get("port") or result.get("Port") or "6379"),
            "password": result.get("password") or result.get("pass") or ""}


def _normalize_result(result: dict, cred_type: str) -> dict:
    """Normalize raw extraction result based on cred type."""
    if not result:
        return {}
    if cred_type == "rabbitmq":
        return _normalize_rabbitmq_result(result)
    elif cred_type == "database":
        return _normalize_database_result(result)
    elif cred_type == "redis":
        return _normalize_redis_result(result)
    # Unknown type — return as-is if it has a host
    return result if result.get("host") else {}


# ── Find candidate deployments ────────────────────────────────────────────────

def _find_candidate_deployments(service_name: str, namespace: str) -> list[tuple]:
    from src.integrations.kubernetes.kubernetes import _get_apps, _labels, _ns
    apps = _get_apps()
    ns = _ns(namespace)
    candidates = []
    seen = set()

    for label in _labels(service_name):
        try:
            result = apps.list_namespaced_deployment(namespace=ns, label_selector=label)
            for dep in (result.items or []):
                if dep.metadata.name not in seen:
                    seen.add(dep.metadata.name)
                    candidates.append((dep, dep.metadata.name, f"label:{label}"))
        except Exception:
            continue
        if candidates:
            break

    # Registry components (prioritize consumer types for messaging creds)
    try:
        from src.pipeline.service_registry import resolve as registry_resolve
        row = registry_resolve(service_name, namespace)
        if row and row.get("components"):
            components = sorted(row["components"].items(),
                                key=lambda x: 0 if any(t in (x[1].get("type") or x[0]).lower() for t in _CONSUMER_TYPES) else 1)
            for comp_name, comp_info in components:
                dep_name = comp_info.get("deployment", comp_name)
                if dep_name in seen:
                    continue
                try:
                    dep = apps.read_namespaced_deployment(name=dep_name, namespace=ns)
                    if dep:
                        seen.add(dep_name)
                        candidates.append((dep, dep_name, f"registry:{comp_name}"))
                except Exception:
                    continue
    except Exception:
        pass

    if not candidates:
        try:
            all_deps = apps.list_namespaced_deployment(namespace=ns)
            for dep in (all_deps.items or []):
                if dep.metadata.name.startswith(service_name) and dep.metadata.name not in seen:
                    seen.add(dep.metadata.name)
                    candidates.append((dep, dep.metadata.name, "prefix"))
        except Exception:
            pass

    logger.info(f"[cred_resolver] {len(candidates)} candidate deployments for '{service_name}'")
    return candidates


# ── Source code fallback ──────────────────────────────────────────────────────

def _discover_from_source_code(service_name: str, namespace: str, cred_type: str) -> dict | None:
    """Last resort: GitLab + LLM to find config pattern (handles Vault, custom)."""
    logger.info(f"[cred_resolver] source code fallback for '{service_name}/{cred_type}'")
    try:
        from src.integrations.gitlab.gitlab import get_repo_for_service, search_service_code, get_service_toc
        repo_info = get_repo_for_service(service_name)
        if not repo_info:
            return None

        query = _CODE_SEARCH_QUERIES.get(cred_type, cred_type)
        code_results = search_service_code.func(service_name=service_name, query=query)
        if not code_results or "No results" in code_results:
            return None

        toc = get_service_toc.func(service_name=service_name)
        binding = _llm_analyze_source_binding(service_name, cred_type, code_results, toc, namespace)
        if not binding or binding.get("source") in ("not_found", "unknown"):
            return None

        save_binding(service_name, namespace, cred_type, binding, discovered_from=f"gitlab:{repo_info['repo_url']}")
        return _extract_using_source_binding(binding, service_name, namespace, cred_type)
    except Exception as e:
        logger.warning(f"[cred_resolver] source code fallback failed: {e}")
        return None


def _llm_analyze_source_binding(service_name: str, cred_type: str, code: str, toc: str, namespace: str) -> dict | None:
    from src.core.llm import get_chat_llm
    prompt = f"""Analyze source code to find how service '{service_name}' loads its {cred_type} config.

Source code:
{code[:6000]}

File structure:
{toc[:2000]}

Return JSON describing where creds come from:
- ConfigMap: {{"source": "configmap", "configmap_name": "<name>", "file_key": "<file>", "json_path": "<path>"}}
- Env var URL: {{"source": "env_url", "env_var": "<VAR>"}}
- Env vars: {{"source": "env", "host_var": "<VAR>", "user_var": "<VAR>", "pass_var": "<VAR>"}}
- Vault: {{"source": "vault", "vault_path": "<path>"}}
- K8s Secret: {{"source": "secret_volume", "secret_name": "<name>", "data_key": "<key>"}}
- Not found: {{"source": "not_found"}}

Return ONLY JSON."""
    try:
        llm = get_chat_llm()
        text = llm.invoke(prompt).content.strip()
        if "```" in text:
            text = text.split("```")[1].strip()
            if text.startswith("json"):
                text = text[4:].strip()
        return json.loads(text)
    except Exception:
        return None


def _extract_using_source_binding(binding: dict, service_name: str, namespace: str, cred_type: str) -> dict | None:
    """Extract from K8s using a source-code-derived binding."""
    from src.integrations.kubernetes.kubernetes import _get_core, _ns
    source = binding.get("source", "")

    if source == "vault":
        logger.info(f"[cred_resolver] vault binding — path='{binding.get('vault_path')}' (needs vault token)")
        return {"source": "vault", "vault_path": binding.get("vault_path", "")}

    if source in ("configmap", "configmap_section"):
        core = _get_core()
        cm_name = binding.get("configmap_name", "")
        file_key = binding.get("file_key", "")
        json_path = binding.get("json_path", "")
        try:
            cm = core.read_namespaced_config_map(name=cm_name, namespace=_ns(namespace))
            content = (cm.data or {}).get(file_key, "")
            if not content:
                return None
            parsed = json.loads(content)
            for part in json_path.split("."):
                if part and isinstance(parsed, dict):
                    parsed = parsed.get(part, {})
            if isinstance(parsed, dict):
                return _normalize_result(parsed, cred_type)
        except Exception:
            pass

    if source == "env_url":
        # Need to find the deployment and read the env var
        candidates = _find_candidate_deployments(service_name, namespace)
        env_var = binding.get("env_var", "")
        for dep, _, _ in candidates:
            env_values = _collect_env_vars(dep)
            val = env_values.get(env_var, "")
            if val:
                p = _parse_url(val)
                if p.get("host"):
                    return _normalize_result(_normalize_parsed_url(p, binding) or {}, cred_type)

    return None


# ── Main entry point ──────────────────────────────────────────────────────────

def resolve_credential(service_name: str, namespace: str, cred_type: str) -> dict | None:
    """
    Resolve ANY credential for a service. Single entry point.

    Args:
        service_name: canonical service name (e.g. "order-service")
        namespace: K8s namespace (e.g. "production")
        cred_type: "rabbitmq", "database", "redis", or any string

    Returns:
        Normalized credential dict or None.
        rabbitmq: {host, port, user, password, vhost, use_https}
        database: {host, port, user, password, database}
        redis: {host, port, password}
    """
    logger.info(f"[cred_resolver] === resolve_credential '{service_name}' ns='{namespace}' type='{cred_type}' ===")

    if not service_name or not namespace:
        return None

    # ── 1. Cache hit ──────────────────────────────────────────────────────
    binding = get_cached_binding(service_name, namespace, cred_type)
    if binding:
        # We have a cached binding — use it to find a deployment and extract
        candidates = _find_candidate_deployments(service_name, namespace)
        for dep, dep_name, _ in candidates:
            result = _extract_value_using_binding(binding, dep, namespace)
            if result:
                normalized = _normalize_result(result, cred_type)
                if normalized:
                    logger.info(f"[cred_resolver] === RESOLVED (cache) '{service_name}/{cred_type}' host={normalized.get('host')} ===")
                    return normalized
        # Cached binding might also be direct (configmap_section with configmap_name)
        if binding.get("source") in ("configmap_section", "configmap"):
            result = _extract_value_using_binding(binding, None, namespace)
            if result:
                normalized = _normalize_result(result, cred_type)
                if normalized:
                    logger.info(f"[cred_resolver] === RESOLVED (cache/configmap) '{service_name}/{cred_type}' host={normalized.get('host')} ===")
                    return normalized

    # ── 2. K8s fast path: ConfigMap named after the service ───────────────
    try:
        from src.integrations.kubernetes.kubernetes import _get_core, _ns
        core = _get_core()
        cm = core.read_namespaced_config_map(name=service_name, namespace=_ns(namespace))
        cm_data = cm.data or {}
        if cm_data:
            logger.info(f"[cred_resolver] fast path: ConfigMap='{service_name}' keys={list(cm_data.keys())}")
            binding = _llm_find_creds_in_configmap(cm_data, cred_type, service_name)
            if binding:
                binding["configmap_name"] = service_name  # ensure it's set
                result = _extract_value_using_binding(binding, None, namespace)
                if result:
                    normalized = _normalize_result(result, cred_type)
                    if normalized:
                        save_binding(service_name, namespace, cred_type, binding, discovered_from=f"k8s:configmap/{service_name}")
                        logger.info(f"[cred_resolver] === RESOLVED (fast path) '{service_name}/{cred_type}' host={normalized.get('host')} ===")
                        return normalized
    except Exception:
        logger.info(f"[cred_resolver] fast path: no ConfigMap named '{service_name}'")

    # ── 3. K8s full path: deployment spec → LLM ───────────────────────────
    candidates = _find_candidate_deployments(service_name, namespace)
    for dep, dep_name, source in candidates:
        spec_dump = _dump_deployment_spec(dep, namespace)
        binding = _llm_find_creds_in_spec(spec_dump, cred_type, service_name)
        if binding:
            result = _extract_value_using_binding(binding, dep, namespace)
            if result:
                normalized = _normalize_result(result, cred_type)
                if normalized:
                    save_binding(service_name, namespace, cred_type, binding, discovered_from=f"k8s:deployment/{dep_name}")
                    logger.info(f"[cred_resolver] === RESOLVED (full path) '{service_name}/{cred_type}' via '{dep_name}' host={normalized.get('host')} ===")
                    return normalized

    # ── 4. Source code fallback (GitLab + LLM) ────────────────────────────
    result = _discover_from_source_code(service_name, namespace, cred_type)
    if result:
        normalized = _normalize_result(result, cred_type)
        if normalized:
            logger.info(f"[cred_resolver] === RESOLVED (source code) '{service_name}/{cred_type}' ===")
            return normalized

    logger.info(f"[cred_resolver] === NOT FOUND '{service_name}/{cred_type}' ===")
    return None
