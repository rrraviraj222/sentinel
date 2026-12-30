"""
Service dependency map — stores and queries which service calls which.

Populated by:
  1. bootstrap — 30 days of GCP traces on startup
  2. runtime learning — every investigation auto-learns new edges
  3. source code scanning — LLM reads source code (fallback)

Cache: cache/service_map/dependency_map.json
"""

import json
import re
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from src.core.llm import invoke_bedrock_raw

_MAP_FILE = Path("cache/service_map/dependency_map.json")
_MAP_FILE.parent.mkdir(parents=True, exist_ok=True)


def load_map() -> dict:
    try:
        text = _MAP_FILE.read_text(encoding="utf-8").strip()
        if text:
            return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass
    return {}


def save_map(dep_map: dict):
    _MAP_FILE.write_text(json.dumps(dep_map, indent=2), encoding="utf-8")


def get_dependencies(service_name: str) -> list[str]:
    """Return list of service names that service_name directly calls."""
    dep_map = load_map()
    svc_data = dep_map.get("services", {}).get(service_name, {})
    return [d["target_service"] for d in svc_data.get("dependencies", [])]


def format_map(dep_map: dict) -> str:
    services = dep_map.get("services", {})
    edges    = dep_map.get("edges", [])
    if not services:
        return "No services in the dependency map."

    # Each service on its own line as a markdown bullet so it renders properly
    built_at = dep_map.get("_built_at", "unknown")
    source = dep_map.get("_source", "unknown")
    lines = [
        f"**Platform Service Dependency Map**",
        f"- Services: `{len(services)}`",
        f"- Edges: `{len(edges)}`",
        f"- Source: `{source}`",
        f"- Built at: `{built_at}`",
        "",
    ]
    for svc_name in sorted(services.keys()):
        exposed = services[svc_name].get("exposed_endpoints", [])
        if exposed:
            lines.append(f"- **{svc_name}** exposes:")
            for ep in exposed:
                lines.append(f"    - `{ep}`")
        deps = services[svc_name].get("dependencies", [])
        if deps:
            for d in deps:
                eps = d.get("endpoints", [])
                call_type = d.get('call_type', '?')
                arrow = "→" if call_type in ("grpc", "http", "?") else "⚡→"
                ep_str = ""
                if eps:
                    ep_str = "\n" + "\n".join(f"    - `{ep}`" for ep in eps)
                lines.append(f"- **{svc_name}** {arrow} `{d['target_service']}` [{call_type}]{ep_str}")
        elif not exposed:
            lines.append(f"- **{svc_name}** → *(no external calls found)*")

    external = {e.get("to", "") for e in edges} - set(services.keys()) - {""}
    if external:
        lines.append(f"\n*External (called but not in map): {', '.join(sorted(external))}*")
    lines.append(f"\n*Total: {len(services)} services, {len(edges)} edges*")
    return "\n".join(lines)


def _find_repo_for_svc(svc_name: str) -> str | None:
    """Map a K8s service name to a GitLab repo name."""
    from src.integrations.gitlab.gitlab import _load_service_map
    all_repos = _load_service_map()
    if not all_repos:
        return None
    if svc_name in all_repos:
        return svc_name
    base = svc_name.split(".")[0]
    if base in all_repos:
        return base
    for suffix in ("-production", "-prod", "-tp", "-media-manager-prod"):
        if base.endswith(suffix):
            short = base[:-len(suffix)]
            if short in all_repos:
                return short
    no_hyphen = base.replace("-", "")
    if no_hyphen in all_repos:
        return no_hyphen
    for suffix in ("-production", "-prod", "-tp"):
        if base.endswith(suffix):
            short_no_hyphen = base[:-len(suffix)].replace("-", "")
            if short_no_hyphen in all_repos:
                return short_no_hyphen
    return None


def discover_endpoints_from_source(service_name: str, repo_name: str) -> list[dict]:
    """Extract declared endpoints AND event publishers/consumers from a service's source code.

    Reads the cached file tree, identifies controller/proto/route/queue files,
    fetches them, and extracts endpoint + event declarations.
    Returns list of {"method": str, "path": str, "type": str} where type is
    whatever transport the code actually uses (determined by LLM).
    """
    from src.integrations.gitlab.gitlab import get_repo_for_service, fetch_file, _list_all_files
    from src.core.pageindex import get_repo_tree, _build_toc

    config = get_repo_for_service(repo_name)
    if not config:
        return []

    repo_url = config["repo_url"]
    ref = config.get("branch", "main")

    tree = get_repo_tree(repo_name)
    if not tree:
        files = _list_all_files(repo_url, ref, config.get("src_path", ""))
        if not files:
            files = _list_all_files(repo_url, ref)
        if not files:
            return []
        tree = get_repo_tree(repo_name, files)
    if not tree:
        return []

    toc = _build_toc(tree)

    pick_prompt = (
        f"From this file tree of '{repo_name}', pick files that DEFINE:\n"
        f"1. API endpoints: .controller.ts, .proto, routes.ts, .gateway.ts, swagger, openapi\n"
        f"2. Event publishers/consumers: queue, sqs, rabbitmq, amqp, event, pubsub, kafka, "
        f"subscriber, consumer, producer, handler, listener, message\n\n"
        f"{toc[:4000]}\n\n"
        f"Return a JSON array of exact file names (leaf nodes). Max 8. ONLY the JSON array."
    )
    try:
        raw = invoke_bedrock_raw(pick_prompt, max_tokens=400)
        picked = json.loads(raw) if raw.strip().startswith("[") else json.loads(
            re.search(r"\[.*\]", raw, re.DOTALL).group()
        )
    except Exception:
        return []

    from src.core.pageindex import _collect_all_nodes
    all_nodes = _collect_all_nodes(tree)
    file_map = {n.title: n.content for n in all_nodes if n.content and "/" in n.content}

    code_parts = []
    for name in picked[:8]:
        path = file_map.get(name, name)
        content = fetch_file(repo_url, path, ref)
        if content and not content.startswith("Error"):
            code_parts.append(f"--- {path} ---\n{content[:5000]}")

    if not code_parts:
        return []

    extract_prompt = (
        f"Extract ALL API endpoints AND async connections from this source code.\n\n"
        f"For each, return a JSON object with: method, path, and type.\n"
        f"- method: the operation (HTTP verb, RPC method name, publish/consume/send/receive, etc.)\n"
        f"- path: the route, service/method, queue name, topic, channel, etc.\n"
        f"- type: the ACTUAL transport/protocol name as it appears in the code\n\n"
        f"{''.join(code_parts)[:30000]}\n\n"
        f"Return ONLY a JSON array."
    )
    try:
        raw = invoke_bedrock_raw(extract_prompt, max_tokens=2000)
        endpoints = json.loads(raw) if raw.strip().startswith("[") else json.loads(
            re.search(r"\[.*\]", raw, re.DOTALL).group()
        )
        return endpoints
    except Exception:
        return []


def enrich_endpoints_from_live_traces(minutes_back: int = 60, traces_per_service: int = 3) -> str:
    """Build/enrich the dependency map from LIVE production traces.

    For each service in the map:
      1. Search GCP Cloud Trace for recent traces involving that service
      2. Resolve each trace to get the full span chain with endpoints
      3. Extract caller→callee edges with exact gRPC methods / HTTP paths
      4. Merge into the dependency map

    This uses REAL production traffic — covers all endpoints, not just integration tests.
    Runs in parallel for speed.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from src.integrations.gcp.gcp_traces import list_recent_trace_ids, _parse_spans, _safe_get, _safe_post
    from src.core.config import GCP_PROJECTS

    dep_map = load_map()
    services = dep_map.get("services", {})
    if not services:
        return "No dependency map exists. Run build_dependency_map_from_integration_tests first."

    svc_names = list(services.keys())

    def _discover_for_service(svc_name: str) -> list[dict]:
        """Find recent traces for a service and extract edges with endpoints."""
        # Strategy 1: Search by service name
        trace_ids = list_recent_trace_ids(svc_name, minutes_back=minutes_back, limit=traces_per_service)

        # Strategy 2: If no traces found by name, search Cloud Logging by endpoint path
        if not trace_ids:
            repo_name = _find_repo_for_svc(svc_name)
            if repo_name:
                endpoints = discover_endpoints_from_source(svc_name, repo_name)
                for ep in endpoints[:3]:  # Try first 3 endpoints
                    path = ep.get("path", "")
                    if not path:
                        continue
                    # Search Cloud Logging for this endpoint to find trace IDs
                    for proj in GCP_PROJECTS:
                        try:
                            log_filter = (
                                f'httpRequest.requestUrl:"{path}"'
                                f' AND timestamp>="{(datetime.now(timezone.utc) - timedelta(minutes=minutes_back)).strftime("%Y-%m-%dT%H:%M:%SZ")}"'
                            )
                            resp = _safe_post(
                                "https://logging.googleapis.com/v2/entries:list",
                                json={
                                    "resourceNames": [f"projects/{proj}"],
                                    "filter": log_filter,
                                    "pageSize": 3,
                                    "orderBy": "timestamp desc",
                                },
                            )
                            if resp.status_code == 200:
                                for entry in resp.json().get("entries", []):
                                    tid = entry.get("trace", "").split("/")[-1]
                                    if tid and len(tid) == 32 and tid not in trace_ids:
                                        trace_ids.append(tid)
                        except Exception:
                            continue
                    if trace_ids:
                        break
        if not trace_ids:
            return []

        edges: list[dict] = []
        for tid in trace_ids:
            # Resolve trace — try v1 across all projects
            for project in GCP_PROJECTS:
                try:
                    resp = _safe_get(
                        f"https://cloudtrace.googleapis.com/v1/projects/{project}/traces/{tid}"
                    )
                    if resp.status_code != 200:
                        continue
                    raw_spans = resp.json().get("spans", [])
                    if not raw_spans:
                        continue
                    spans, _ = _parse_spans(raw_spans)

                    # Build parent→child map from span IDs
                    span_by_id = {s.get("span_id", ""): s for s in spans}
                    for span in spans:
                        parent_id = span.get("labels", {}).get("parent_span_id", "")
                        parent = span_by_id.get(parent_id)
                        if not parent:
                            continue
                        caller_svc = parent.get("service", "")
                        callee_svc = span.get("service", "")
                        if not caller_svc or not callee_svc or caller_svc == callee_svc:
                            continue
                        if caller_svc == "unknown" or callee_svc == "unknown":
                            continue

                        # Extract endpoint from the span
                        endpoint = ""
                        rpc_svc = span.get("rpc_service", "")
                        rpc_method = span.get("rpc_method", "")
                        http_target = span.get("http_target", "")
                        if rpc_svc and rpc_method:
                            endpoint = f"{rpc_svc}/{rpc_method}"
                        elif http_target:
                            endpoint = http_target

                        is_grpc = bool(rpc_svc) or span.get("grpc_status") is not None
                        edges.append({
                            "from": caller_svc,
                            "to": callee_svc,
                            "call_type": "grpc" if is_grpc else "http",
                            "endpoint": endpoint,
                            "trace_id": tid,
                        })
                    break  # Found trace in this project, no need to try others
                except Exception:
                    continue
        return edges

    # Run all services in parallel
    all_edges: list[dict] = []
    discovered_services = 0
    with ThreadPoolExecutor(max_workers=min(len(svc_names), 10)) as executor:
        futures = {executor.submit(_discover_for_service, svc): svc for svc in svc_names}
        for future in as_completed(futures, timeout=120):
            try:
                edges = future.result()
                if edges:
                    all_edges.extend(edges)
                    discovered_services += 1
            except Exception:
                continue

    if not all_edges:
        return f"No live traces found for any of {len(svc_names)} services in the last {minutes_back} minutes."

    # Merge edges into dependency map
    new_endpoints = 0
    new_edges_count = 0
    for edge in all_edges:
        src, dst = edge["from"], edge["to"]
        ep = edge.get("endpoint", "")

        # Ensure both services exist in the map
        services.setdefault(src, {"dependencies": []})
        services.setdefault(dst, {"dependencies": []})

        # Find or create the dependency entry
        src_deps = services[src]["dependencies"]
        existing_dep = next((d for d in src_deps if d["target_service"] == dst), None)
        if not existing_dep:
            existing_dep = {"target_service": dst, "call_type": edge["call_type"], "endpoints": []}
            src_deps.append(existing_dep)
            new_edges_count += 1

        # Add endpoint if new
        if ep and ep not in existing_dep.get("endpoints", []):
            existing_dep.setdefault("endpoints", []).append(ep)
            new_endpoints += 1

    # Sync into edges list
    existing_edge_keys = {(e["from"], e["to"]) for e in dep_map.get("edges", [])}
    for edge in all_edges:
        key = (edge["from"], edge["to"])
        if key not in existing_edge_keys:
            dep_map.setdefault("edges", []).append({
                "from": edge["from"], "to": edge["to"],
                "call_type": edge["call_type"],
                "endpoints": [edge["endpoint"]] if edge.get("endpoint") else [],
            })
            existing_edge_keys.add(key)
        else:
            # Merge endpoint into existing edge
            ep = edge.get("endpoint", "")
            if ep:
                for e in dep_map["edges"]:
                    if e["from"] == edge["from"] and e["to"] == edge["to"]:
                        if ep not in e.get("endpoints", []):
                            e.setdefault("endpoints", []).append(ep)
                        break

    dep_map["_live_enriched_at"] = datetime.now(timezone.utc).isoformat()
    save_map(dep_map)

    total_services = len(services)
    return (
        f"Live trace enrichment complete (last {minutes_back} min):\n"
        f"  Services with traces: {discovered_services}/{total_services}\n"
        f"  New edges discovered: {new_edges_count}\n"
        f"  New endpoints added: {new_endpoints}\n"
        f"  Total edges now: {len(dep_map.get('edges', []))}\n"
        f"  Traces analyzed: {len(all_edges)} spans across {len(svc_names)} services"
    )


def build_from_source_code(scope: str = "all") -> str:
    """
    Fallback: scan service source code via GitLab to infer dependencies.
    Prefer build_from_integration_tests() when possible — it uses real traces.
    """
    from src.integrations.gitlab.gitlab import (
        _load_service_map, _fetch_relevant_files, _auto_discover_if_missing,
    )

    existing_map = load_map()
    if existing_map and scope == "all" and existing_map.get("_complete"):
        return format_map(existing_map)

    _auto_discover_if_missing("_trigger_discovery_")
    all_repos = _load_service_map()
    if not all_repos:
        return "No service repos found. Run discover_and_register_repos first."

    if scope == "all":
        repo_names = list(all_repos.keys())
        prompt = (
            f"From this list of repos, pick ONLY the main application/microservice repos.\n"
            f"Exclude: CI/CD repos (-ci, -cd), infra, docs, libraries, test-only repos.\n"
            f"Include: actual backend services, APIs, gateways, workers.\n\n"
            f"Repos:\n{json.dumps(repo_names)}\n\n"
            f"Return a JSON array of repo names to scan. Max 20. Return ONLY the JSON array."
        )
        raw = invoke_bedrock_raw(prompt, max_tokens=1000)
        try:
            services_to_scan = json.loads(raw)
        except json.JSONDecodeError:
            m = re.search(r"\[.*\]", raw, re.DOTALL)
            services_to_scan = json.loads(m.group()) if m else list(all_repos.keys())[:15]
    else:
        services_to_scan = [s.strip() for s in scope.split(",")]

    dep_map = existing_map if existing_map else {"services": {}, "edges": []}
    scanned, errors = [], []

    for svc_name in services_to_scan:
        if svc_name not in all_repos or svc_name in dep_map.get("services", {}):
            scanned.append(svc_name)
            continue

        config = all_repos[svc_name]
        code   = _fetch_relevant_files(
            config["repo_url"], config.get("branch", "main"), config.get("src_path", ""),
            "service client http grpc fetch axios module controller gateway config environment",
            service_name=svc_name,
        )
        if not code or "could not" in code.lower():
            errors.append(svc_name)
            continue

        result = _extract_from_code(svc_name, code)
        deps   = result.get("dependencies", [])
        dep_map.setdefault("services", {})[svc_name] = {
            "repo_url": config["repo_url"], "dependencies": deps,
        }
        for dep in deps:
            dep_map.setdefault("edges", []).append({
                "from": svc_name, "to": dep.get("target_service", "unknown"),
                "call_type": dep.get("call_type", "unknown"), "endpoints": dep.get("endpoints", []),
            })
        scanned.append(svc_name)

    if scope == "all":
        dep_map["_complete"] = True
    save_map(dep_map)
    return (
        f"Scanned {len(scanned)} services ({len(errors)} failed)\n"
        + (f"Errors: {', '.join(errors)}\n" if errors else "")
        + "\n" + format_map(dep_map)
    )


def _extract_from_code(service_name: str, code: str) -> dict:
    prompt = (
        f'Analyze source code from service "{service_name}" and identify ALL external service calls.\n'
        f"Look for: HTTP clients, gRPC stubs, message queues, DB connections, env vars pointing to service URLs.\n\n"
        f'Return JSON: {{"service": "{service_name}", "dependencies": [{{'
        f'"target_service": "name", "call_type": "http|grpc|queue|database", '
        f'"endpoints": ["POST /path", "ServiceName/MethodName"], "env_var": ""}}]}}\n\n'
        f"Source code:\n{code[:10000]}\n\nReturn ONLY valid JSON."
    )
    raw = invoke_bedrock_raw(prompt, max_tokens=2000)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        return json.loads(m.group()) if m else {"service": service_name, "dependencies": []}


def discover_missing_services() -> str:
    """Find microservice repos NOT yet in the dependency map and scan their source code.

    Uses LLM to filter the 146 registered repos down to actual microservices,
    then scans any that aren't already in the map.
    Runs in PARALLEL for speed.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from src.integrations.gitlab.gitlab import _load_service_map, _fetch_relevant_files

    dep_map = load_map()
    services = dep_map.get("services", {})
    all_repos = _load_service_map()
    if not all_repos:
        return "No service repos registered."

    # Ask LLM to pick actual microservices from the full repo list
    repo_names = list(all_repos.keys())
    prompt = (
        f"From this list of repos, pick ONLY the main application/microservice repos.\n"
        f"Exclude: CI/CD repos (-ci, -cd), infra, docs, libraries, test-only repos, "
        f"e2e tests, synth monitors, UI/frontend repos, tools, utilities.\n"
        f"Include: actual backend services, APIs, gateways, workers, processors.\n\n"
        f"Repos:\n{json.dumps(repo_names)}\n\n"
        f"Return a JSON array of repo names. ONLY the JSON array."
    )
    try:
        raw = invoke_bedrock_raw(prompt, max_tokens=1500)
        microservice_repos = json.loads(raw) if raw.strip().startswith("[") else json.loads(
            re.search(r"\[.*\]", raw, re.DOTALL).group()
        )
    except Exception:
        return "Failed to identify microservice repos."

    # Find which ones are NOT already in the map (check both repo name and K8s name)
    existing_svc_names = set(services.keys())
    existing_repos = set()
    for svc_name in existing_svc_names:
        repo = _find_repo_for_svc(svc_name)
        if repo:
            existing_repos.add(repo)

    missing = [r for r in microservice_repos if r in all_repos and r not in existing_repos]
    if not missing:
        return f"All identified microservices are already in the map ({len(existing_svc_names)} services)."

    def _scan_one(repo_name: str) -> tuple[str, dict | None, str]:
        config = all_repos[repo_name]
        try:
            code = _fetch_relevant_files(
                config["repo_url"], config.get("branch", "main"), config.get("src_path", ""),
                "service client http grpc fetch axios module controller gateway config environment",
                service_name=repo_name,
            )
            if not code or "could not" in code.lower():
                return (repo_name, None, "no code")
        except Exception as e:
            return (repo_name, None, str(e)[:100])

        result = _extract_from_code(repo_name, code)
        return (repo_name, result, "")

    added, errors = 0, 0
    with ThreadPoolExecutor(max_workers=min(len(missing), 8)) as executor:
        futures = {executor.submit(_scan_one, r): r for r in missing}
        for future in as_completed(futures, timeout=300):
            try:
                repo_name, result, err = future.result()
            except Exception:
                errors += 1
                continue
            if not result:
                if err:
                    errors += 1
                continue

            deps = result.get("dependencies", [])
            config = all_repos[repo_name]
            services[repo_name] = {
                "repo_url": config["repo_url"], "dependencies": deps,
            }
            for dep in deps:
                dep_map.setdefault("edges", []).append({
                    "from": repo_name, "to": dep.get("target_service", "unknown"),
                    "call_type": dep.get("call_type", "unknown"),
                    "endpoints": dep.get("endpoints", []),
                })
            added += 1

    save_map(dep_map)
    return (
        f"Missing service discovery complete: {added} new services added, "
        f"{errors} errors, {len(missing)} scanned in parallel. "
        f"Total services now: {len(services)}"
    )



def discover_all_exposed_endpoints() -> str:
    """Discover ALL endpoints each service exposes by scanning source code.
    Runs in PARALLEL. Stores results in exposed_endpoints field per service."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    dep_map = load_map()
    services = dep_map.get("services", {})
    if not services:
        return "No dependency map exists."

    svc_with_repo = []
    for svc_name in services:
        if services[svc_name].get("exposed_endpoints"):
            continue
        repo_name = _find_repo_for_svc(svc_name)
        if repo_name:
            svc_with_repo.append((svc_name, repo_name))

    if not svc_with_repo:
        return f"All {len(services)} services already have exposed endpoints."

    def _discover(svc_name: str, repo_name: str) -> tuple[str, list]:
        try:
            return (svc_name, discover_endpoints_from_source(svc_name, repo_name))
        except Exception:
            return (svc_name, [])

    discovered = 0
    with ThreadPoolExecutor(max_workers=min(len(svc_with_repo), 8)) as executor:
        futures = {executor.submit(_discover, s, r): s for s, r in svc_with_repo}
        for future in as_completed(futures, timeout=180):
            try:
                svc_name, eps = future.result()
                if eps:
                    formatted = []
                    for ep in eps:
                        m, p, t = ep.get("method", ""), ep.get("path", ""), ep.get("type", "")
                        formatted.append(f"{m} {p} [{t}]" if t else f"{m} {p}")
                    services[svc_name]["exposed_endpoints"] = formatted
                    discovered += 1
            except Exception:
                continue

    save_map(dep_map)
    return (
        f"Exposed endpoint discovery complete: {discovered}/{len(svc_with_repo)} services, "
        f"total services: {len(services)}"
    )


def enrich_endpoints_from_source() -> str:
    """Enrich outgoing call endpoints for all services by scanning source code.
    Runs in PARALLEL. Finds endpoints used in each service-to-service call."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from src.integrations.gitlab.gitlab import _load_service_map, _fetch_relevant_files

    dep_map = load_map()
    if not dep_map.get("services"):
        return "No dependency map to enrich. Run build_dependency_map_from_integration_tests first."

    all_repos = _load_service_map()
    if not all_repos:
        return "No service repos registered."

    services = dep_map.get("services", {})

    to_enrich: list[tuple[str, dict, list, str]] = []
    for svc_name, svc_data in services.items():
        deps = svc_data.get("dependencies", [])
        if not deps:
            continue
        repo_name = _find_repo_for_svc(svc_name)
        if repo_name:
            to_enrich.append((svc_name, svc_data, deps, repo_name))

    if not to_enrich:
        return "No services with dependencies found to enrich."

    def _enrich_one(svc_name: str, all_deps: list, repo_name: str) -> tuple[str, list | None, str]:
        config = all_repos[repo_name]
        try:
            code = _fetch_relevant_files(
                config["repo_url"], config.get("branch", "main"), config.get("src_path", ""),
                "gRPC client stub proto service call HTTP request fetch axios controller route endpoint "
                "SQS RabbitMQ amqp queue publish subscribe event message consumer producer",
                service_name=repo_name,
            )
            if not code or "could not" in code.lower():
                return (svc_name, None, "no code")
        except Exception as e:
            return (svc_name, None, str(e)[:100])

        target_names = [d["target_service"] for d in all_deps]
        existing_eps = {d["target_service"]: d.get("endpoints", []) for d in all_deps}
        prompt = (
            f'Service "{svc_name}" calls these services: {json.dumps(target_names)}\n'
            f"Already known endpoints: {json.dumps(existing_eps)}\n"
            f"From the source code below, find ALL endpoints used to call each target service "
            f"including any NOT in the known list above.\n"
            f"Include sync AND async connections.\n"
            f"Use the ACTUAL transport/protocol name from the code as the type.\n\n"
            f"Return JSON array: [{{\"target_service\": \"name\", "
            f"\"endpoints\": [\"endpoint1\", \"endpoint2\"]}}]\n\n"
            f"Source code:\n{code[:10000]}\n\nReturn ONLY the JSON array."
        )
        try:
            raw = invoke_bedrock_raw(prompt, max_tokens=1000)
            results = json.loads(raw) if raw.strip().startswith("[") else json.loads(
                re.search(r"\[.*\]", raw, re.DOTALL).group()
            )
            return (svc_name, results, "")
        except Exception as e:
            return (svc_name, None, str(e)[:100])

    enriched, error_count = 0, 0
    with ThreadPoolExecutor(max_workers=min(len(to_enrich), 8)) as executor:
        futures = {
            executor.submit(_enrich_one, svc_name, deps, repo_name): svc_name
            for svc_name, _, deps, repo_name in to_enrich
        }
        for future in as_completed(futures, timeout=180):
            svc_name = futures[future]
            try:
                _, results, err = future.result()
            except Exception:
                error_count += 1
                continue
            if not results:
                if err:
                    error_count += 1
                continue

            deps = services[svc_name].get("dependencies", [])
            for item in results:
                target = item.get("target_service", "")
                eps = item.get("endpoints", [])
                if not target or not eps:
                    continue
                for dep in deps:
                    if dep["target_service"] == target:
                        existing = dep.get("endpoints", [])
                        for ep in eps:
                            if ep and ep not in existing:
                                existing.append(ep)
                        dep["endpoints"] = existing
                        break
            enriched += 1

    for edge in dep_map.get("edges", []):
        src_deps = services.get(edge["from"], {}).get("dependencies", [])
        for dep in src_deps:
            if dep["target_service"] == edge["to"] and dep.get("endpoints"):
                existing = edge.get("endpoints", [])
                for ep in dep["endpoints"]:
                    if ep not in existing:
                        existing.append(ep)
                edge["endpoints"] = existing

    save_map(dep_map)
    no_deps = len(services) - len(to_enrich)
    return (
        f"Endpoint enrichment complete: {enriched} services enriched, "
        f"{no_deps} have no dependencies, {len(to_enrich) - enriched - error_count} no repo, "
        f"{error_count} errors (ran {len(to_enrich)} in parallel)"
    )
