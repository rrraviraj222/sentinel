from __future__ import annotations

from datetime import datetime, timedelta, timezone
from collections import defaultdict
from pathlib import Path
from typing import Any
import json
import logging
import logging.handlers


# ── Bootstrap logger ────────────────────────────────────────────────────────────────────────────────────

_LOG_DIR = Path(__file__).resolve().parents[3] / "logs"
_LOG_DIR.mkdir(exist_ok=True)
_LOG_FILE = _LOG_DIR / "bootstrap.log"


def _build_logger() -> logging.Logger:
    logger = logging.getLogger("bootstrap")
    if logger.handlers:
        return logger
    logger.setLevel(logging.DEBUG)

    fh = logging.handlers.RotatingFileHandler(
        _LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        fmt="%(asctime)s [%(levelname)-8s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    ))

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(
        fmt="%(asctime)s [BOOTSTRAP] %(message)s",
        datefmt="%H:%M:%S",
    ))

    logger.addHandler(fh)
    logger.addHandler(ch)
    logger.propagate = False
    return logger


_log = _build_logger()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


BOOTSTRAP_META_PATH = Path("data/dependency_bootstrap_meta.json")


def _ensure_data_dir() -> None:
    BOOTSTRAP_META_PATH.parent.mkdir(parents=True, exist_ok=True)


def load_bootstrap_meta() -> dict:
    if not BOOTSTRAP_META_PATH.exists():
        return {}
    try:
        return json.loads(BOOTSTRAP_META_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_bootstrap_meta(meta: dict) -> None:
    _ensure_data_dir()
    BOOTSTRAP_META_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def mark_bootstrap_completed(days: int, namespace: str, result: dict) -> None:
    save_bootstrap_meta({
        "last_bootstrap_at": _iso(_now()),
        "days": days,
        "namespace": namespace,
        "result": result,
    })


def bootstrap_age_hours() -> float | None:
    ts = load_bootstrap_meta().get("last_bootstrap_at")
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (_now() - dt).total_seconds() / 3600
    except Exception:
        return None


def should_refresh_bootstrap(max_age_hours: int = 24) -> tuple[bool, str]:
    age = bootstrap_age_hours()
    if age is None:
        return True, "No previous bootstrap metadata found."
    if age >= max_age_hours:
        return True, f"Bootstrap is stale: {age:.1f}h old."
    return False, f"Bootstrap is fresh: {age:.1f}h old."


def normalize_service_name(name: str) -> str:
    if not name:
        return "unknown"
    name = name.strip()
    # Strip pod hash suffixes: service-abc123-xyz
    parts = name.split("-")
    if len(parts) >= 3:
        last = parts[-1]
        second_last = parts[-2]
        if len(last) >= 5 and any(c.isdigit() for c in second_last):
            name = "-".join(parts[:-2])
    return name


def fetch_historical_trace_events(
    namespace: str,
    start_time: str,
    end_time: str,
    limit: int = 5000,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        from src.integrations.gcp.gcp_logging import _query_logs
        from src.core.config import GCP_PROJECTS

        log_filter = (
            f'timestamp>="{start_time}" AND timestamp<="{end_time}"'
            f' AND resource.labels.namespace_name="{namespace}"'
        )
        _log.info(f"Fetching logs: namespace={namespace} projects={GCP_PROJECTS} limit={limit}")
        for project in GCP_PROJECTS:
            _log.debug(f"Querying project={project}")
            batch = _query_logs(project, log_filter, limit=limit)
            if isinstance(batch, list):
                clean = [e for e in batch if "error" not in e]
                events.extend(clean)
                _log.debug(f"project={project} returned {len(batch)} entries ({len(clean)} clean)")
            if len(events) >= limit:
                break
    except Exception as e:
        _log.error(f"fetch_historical_trace_events failed: {e}")
    _log.info(f"Events fetched: {len(events)}")
    return events[:limit]


def _trace_id(event: dict[str, Any]) -> str:
    raw = (
        event.get("trace")
        or event.get("trace_id")
        or event.get("logging.googleapis.com/trace")
        or ""
    )
    # GCP trace format: "projects/<proj>/traces/<id>" — extract just the ID
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1]
    return raw


def _service(event: dict[str, Any]) -> str:
    service = (
        event.get("service")
        or event.get("service_name")
        or event.get("container_name")
        or event.get("resource", {}).get("labels", {}).get("container_name")
        or event.get("resource", {}).get("labels", {}).get("pod_name")
        or ""
    )
    return normalize_service_name(service) if service else "unknown"


def _endpoint(event: dict[str, Any]) -> str:
    return (
        event.get("endpoint")
        or event.get("path")
        or event.get("httpRequest", {}).get("requestUrl")
        or ""
    )


def _timestamp(event: dict[str, Any]) -> str:
    return (
        event.get("timestamp")
        or event.get("time")
        or event.get("receiveTimestamp")
        or ""
    )


def _span_id(event: dict[str, Any]) -> str:
    return (
        event.get("span_id")
        or event.get("spanId")
        or event.get("span")
        or event.get("logging.googleapis.com/spanId")
        or ""
    )


def _parent_span_id(event: dict[str, Any]) -> str:
    return (
        event.get("parent_span_id")
        or event.get("parentSpanId")
        or event.get("parent_span")
        or ""
    )


def group_events_by_trace(
    events: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        tid = _trace_id(event)
        if tid:
            grouped[tid].append(event)
    return grouped


def build_service_flow_from_trace(
    events: list[dict[str, Any]],
) -> list[dict[str, str]]:
    ordered = sorted(events, key=_timestamp)
    flow = []
    seen: set[str] = set()
    for event in ordered:
        service = _service(event)
        if service == "unknown" or service in seen:
            continue
        seen.add(service)
        flow.append({"service": service, "endpoint": _endpoint(event)})
    return flow


def extract_edges_from_span_tree(
    trace_id: str,
    events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build dependency edges from actual span parent/child relationships.
    More accurate than timestamp ordering."""
    span_map: dict[str, dict[str, Any]] = {}
    for event in events:
        sid = _span_id(event)
        if sid:
            span_map[sid] = event

    if not span_map:
        return []

    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple] = set()

    for child_event in span_map.values():
        parent_sid = _parent_span_id(child_event)
        if not parent_sid:
            continue
        parent_event = span_map.get(parent_sid)
        if not parent_event:
            continue

        source = _service(parent_event)
        target = _service(child_event)

        if not source or not target or source == "unknown" or target == "unknown" or source == target:
            continue

        edge_key = (source, target, _endpoint(child_event))
        if edge_key in seen_edges:
            continue
        seen_edges.add(edge_key)

        edges.append({
            "source_service": source,
            "target_service": target,
            "endpoint": _endpoint(child_event),
            "protocol": "unknown",
            "method": "",
            "trace_id": trace_id,
            "source": "span_parent_child",
        })

    return edges


def resolve_trace_spans(
    trace_id: str,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    """Resolve a trace_id to Cloud Trace spans. Falls back safely to []."""
    try:
        from src.integrations.gcp.gcp_traces import _fetch_trace_v1
        from src.core.config import GCP_PROJECTS
        projects = [project_id] if project_id else GCP_PROJECTS
        for proj in projects:
            raw = _fetch_trace_v1(proj, trace_id)
            if raw and raw.get("spans"):
                _log.debug(f"trace={trace_id[:16]} resolved via Cloud Trace v1 project={proj} spans={len(raw['spans'])}")
                return raw["spans"]
    except Exception as e:
        _log.debug(f"trace={trace_id[:16]} Cloud Trace resolve failed: {e}")
    return []


def _span_attributes(span: dict[str, Any]) -> dict[str, Any]:
    attrs = span.get("attributes") or span.get("labels") or {}
    if isinstance(attrs, dict) and "attributeMap" in attrs:
        attrs = attrs["attributeMap"]
    cleaned = {}
    for key, value in attrs.items():
        if isinstance(value, dict):
            cleaned[key] = (
                value.get("stringValue") or value.get("intValue")
                or value.get("boolValue") or value.get("value") or ""
            )
        else:
            cleaned[key] = value
    return cleaned


def _span_service(span: dict[str, Any]) -> str:
    attrs = _span_attributes(span)
    # Prefer service.name (set by the app via OTel SDK) over infrastructure labels
    # g.co/r/generic_task/job is the K8s deployment name — different format, skip it
    service = (
        attrs.get("service.name")
        or attrs.get("k8s.deployment.name")
        or attrs.get("k8s.container.name")
        or attrs.get("container_name")
        or span.get("service")
        or ""
    )
    return normalize_service_name(str(service)) if service else "unknown"


def _normalize_endpoint(endpoint: str) -> str:
    """Replace UUIDs and numeric IDs in URL paths with {id} placeholder."""
    if not endpoint:
        return endpoint
    import re
    # Replace UUIDs: 8-4-4-4-12 hex pattern
    endpoint = re.sub(
        r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',
        '{id}', endpoint, flags=re.IGNORECASE
    )
    # Replace pure numeric path segments e.g. /plans/12345/buys
    endpoint = re.sub(r'(?<=/)(\d+)(?=/|$)', '{id}', endpoint)
    return endpoint


def _span_endpoint(span: dict[str, Any]) -> str:
    attrs = _span_attributes(span)
    # gRPC
    rpc_svc    = attrs.get("rpc.service") or ""
    rpc_method = attrs.get("rpc.method") or ""
    if rpc_svc and rpc_method:
        return f"{rpc_svc}/{rpc_method}"
    grpc_method = attrs.get("grpc.method") or ""
    if grpc_method:
        return grpc_method.lstrip("/")
    if span.get("rpc_service") and span.get("rpc_method"):
        return f"{span['rpc_service']}/{span['rpc_method']}"
    # Messaging (any system) — prefer specific message type, fall back to destination
    if attrs.get("messaging.system") or attrs.get("messaging.operation"):
        # Some frameworks encode message type as URN e.g. "urn:message:Namespace:TypeName"
        msg_type = attrs.get("messaging.masstransit.message_types") or attrs.get("messaging.message_type") or ""
        if msg_type:
            return msg_type.rsplit(":", 1)[-1]
        dest = attrs.get("messaging.destination.name") or attrs.get("messaging.destination") or ""
        if dest and dest not in ("bus", ""):
            return dest
    # HTTP
    raw = str(
        attrs.get("http.target") or attrs.get("http.route") or attrs.get("http.url")
        or attrs.get("/http/target") or span.get("http_target") or ""
    )
    if raw:
        # Strip full URL down to path only: http://host/path?query -> /path
        if raw.startswith("http"):
            from urllib.parse import urlparse
            raw = urlparse(raw).path
        return _normalize_endpoint(raw)
    return ""


def _span_method(span: dict[str, Any]) -> str:
    attrs = _span_attributes(span)
    return str(attrs.get("http.method") or attrs.get("/http/method") or attrs.get("rpc.method") or span.get("rpc_method") or "")


# ── Protocol detection factory ───────────────────────────────────────────────

_PROTOCOL_CONFIG: dict[str, Any] | None = None


def _load_protocol_config() -> dict[str, Any]:
    global _PROTOCOL_CONFIG
    if _PROTOCOL_CONFIG is None:
        config_path = Path(__file__).resolve().parents[3] / "config" / "span_protocols.json"
        try:
            _PROTOCOL_CONFIG = json.loads(config_path.read_text(encoding="utf-8"))
        except Exception as e:
            _log.warning(f"Could not load span_protocols.json: {e} — using empty config")
            _PROTOCOL_CONFIG = {"protocols": {}, "use_value_protocols": {}, "span_kind_fallback": {}}
    return _PROTOCOL_CONFIG


def _attr_matches(attrs: dict, entry: str) -> bool:
    """Check a single match_any entry: 'attr' or 'attr=value'."""
    if "=" in entry:
        key, val = entry.split("=", 1)
        return str(attrs.get(key, "")) == val
    return attrs.get(entry) is not None


def _span_protocol(span: dict[str, Any]) -> str:
    """Config-driven protocol factory. Each protocol defines its own match conditions.
    No ordering dependency — add new protocols to config/span_protocols.json."""
    attrs = _span_attributes(span)
    cfg = _load_protocol_config()

    # 1. use_value_protocols — attr value IS the protocol name (e.g. db.system=postgresql)
    for attr_key, meta in cfg.get("use_value_protocols", {}).items():
        val = attrs.get(attr_key)
        if val is None and attr_key == "rpc.system":
            val = span.get("rpc_system")
        if val:
            prefix = meta.get("value_prefix", "")
            return f"{prefix}{val}"

    # 2. Protocol objects — each defines match_any + optional exclude_if_present
    for protocol, defn in cfg.get("protocols", {}).items():
        # Check excludes first
        if any(attrs.get(ex) for ex in defn.get("exclude_if_present", [])):
            continue
        # Check match_any attrs
        matched = any(_attr_matches(attrs, entry) for entry in defn.get("match_any", []))
        # Check match_any_span_keys (pre-parsed span fields)
        if not matched:
            matched = any(span.get(k) for k in defn.get("match_any_span_keys", []))
        if matched:
            return protocol

    # 3. Span kind fallback
    kind = str(span.get("kind") or span.get("spanKind") or "").upper()
    fallback = cfg.get("span_kind_fallback", {})
    if kind in fallback:
        return fallback[kind]

    return "unknown"


def _is_infrastructure_span(span: dict[str, Any]) -> bool:
    """True if this span is an infrastructure call (db, net) — not a service-to-service dependency."""
    protocol = _span_protocol(span)
    cfg = _load_protocol_config()
    defn = cfg.get("protocols", {}).get(protocol, {})
    return bool(defn.get("is_infrastructure"))


def _span_id_from_span(span: dict[str, Any]) -> str:
    return str(span.get("spanId") or span.get("span_id") or span.get("id") or "")


def _parent_span_id_from_span(span: dict[str, Any]) -> str:
    parent = span.get("parentSpanId") or span.get("parent_span_id") or span.get("parentId") or ""
    if isinstance(parent, dict):
        return str(parent.get("spanId") or parent.get("id") or "")
    return str(parent or "")


def extract_edges_from_cloud_trace_spans(
    trace_id: str,
    spans: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build dependency edges from Cloud Trace parent/child span relationships."""
    span_map = {_span_id_from_span(s): s for s in spans if _span_id_from_span(s)}
    if not span_map:
        return []

    edges: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    for child_span in span_map.values():
        parent_id = _parent_span_id_from_span(child_span)
        if not parent_id:
            continue
        parent_span = span_map.get(parent_id)
        if not parent_span:
            continue

        source = _span_service(parent_span)
        target = _span_service(child_span)
        if not source or not target or source == "unknown" or target == "unknown" or source == target:
            continue

        endpoint = _span_endpoint(child_span)
        method   = _span_method(child_span)
        protocol = _span_protocol(child_span)

        # Skip infrastructure spans — db, net, etc. are not service-to-service dependencies
        if _is_infrastructure_span(child_span):
            continue
        key = (source, target, endpoint, method, protocol)
        if key in seen:
            continue
        seen.add(key)

        edges.append({
            "source_service": source,
            "target_service": target,
            "endpoint":       endpoint,
            "method":         method,
            "protocol":       protocol,
            "trace_id":       trace_id,
            "source":         "cloud_trace_span",
        })

    return edges


def extract_dependency_edges_from_trace(
    trace_id: str,
    events: list[dict[str, Any]],
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    """
    Best-effort extraction order:
    1. Cloud Trace API spans  (real endpoint/method/protocol)
    2. span_id/parent_span_id from log events
    3. timestamp ordering fallback
    """
    spans = resolve_trace_spans(trace_id=trace_id, project_id=project_id)
    if spans:
        cloud_edges = extract_edges_from_cloud_trace_spans(trace_id=trace_id, spans=spans)
        if cloud_edges:
            return cloud_edges

    span_edges = extract_edges_from_span_tree(trace_id=trace_id, events=events)
    if span_edges:
        return span_edges

    flow = build_service_flow_from_trace(events)
    if len(flow) < 2:
        return []
    fallback_edges = extract_edges_from_flow(trace_id=trace_id, flow=flow)
    for edge in fallback_edges:
        edge["source"] = "timestamp_fallback"
    return fallback_edges


def extract_edges_from_flow(
    trace_id: str,
    flow: list[dict[str, str]],
) -> list[dict[str, Any]]:
    edges = []
    for i in range(len(flow) - 1):
        source = flow[i]["service"]
        target = flow[i + 1]["service"]
        if source == target:
            continue
        edges.append({
            "source_service": source,
            "target_service": target,
            "endpoint": flow[i + 1].get("endpoint", ""),
            "protocol": "unknown",
            "method": "",
            "trace_id": trace_id,
        })
    return edges


def bootstrap_dependency_graph(
    days: int = 30,
    namespace: str = "",
    limit: int = 5000,
    project_id: str | None = None,
    workers: int = 10,
) -> dict[str, Any]:
    from src.integrations.knowledge_graph.dependency_core import learn_from_runtime_trace, create_graph_snapshot
    from concurrent.futures import ThreadPoolExecutor, as_completed

    end = _now()
    start = end - timedelta(days=days)
    _log.info(f"Bootstrap starting: days={days} namespace={namespace} limit={limit} workers={workers}")
    _log.info(f"Time window: {_iso(start)} → {_iso(end)}")

    events = fetch_historical_trace_events(
        namespace=namespace,
        start_time=_iso(start),
        end_time=_iso(end),
        limit=limit,
    )

    grouped = group_events_by_trace(events)
    _log.info(f"Traces grouped: {len(grouped)} unique trace IDs")

    # ── Parallel trace resolution ─────────────────────────────────────────────
    def _resolve_one(item):
        tid, tevents = item
        return tid, extract_dependency_edges_from_trace(
            trace_id=tid, events=tevents, project_id=project_id,
        )

    all_results: list[tuple] = []
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_resolve_one, item): item[0] for item in grouped.items()}
        for future in as_completed(futures):
            completed += 1
            try:
                all_results.append(future.result())
            except Exception as e:
                _log.debug(f"trace resolution failed: {e}")
            if completed % 50 == 0:
                _log.info(f"Progress: {completed}/{len(grouped)} traces resolved")
    # ─────────────────────────────────────────────────────────────────────────

    learned_edges: list[dict] = []
    trace_count = 0
    cloud_trace_edge_count = 0
    span_edge_count = 0
    fallback_edge_count = 0

    for trace_id, edges in all_results:
        if not edges:
            continue
        trace_count += 1
        for edge in edges:
            src = edge.get("source", "")
            if src == "cloud_trace_span":
                cloud_trace_edge_count += 1
            elif src == "span_parent_child":
                span_edge_count += 1
            else:
                fallback_edge_count += 1

            learned_edges.append(
                learn_from_runtime_trace(
                    source_service=edge["source_service"],
                    target_service=edge["target_service"],
                    endpoint=edge.get("endpoint", ""),
                    method=edge.get("method", ""),
                    protocol=edge.get("protocol", "unknown"),
                    trace_id=edge.get("trace_id", ""),
                    learning_source="historical_bootstrap",
                )
            )


    try:
        create_graph_snapshot(reason=f"historical_bootstrap_{days}d")
    except Exception:
        pass

    # Enrich registry gcp column — only if registry rows already exist for this namespace
    try:
        from src.pipeline.service_registry import enrich_gcp_names, _all_rows
        if _all_rows(namespace):
            gcp_names = list({
                name
                for edge in learned_edges
                for name in (edge.get("source_service", ""), edge.get("target_service", ""))
                if name and name != "unknown"
            })
            if gcp_names:
                enriched = enrich_gcp_names(gcp_names, namespace)
                _log.info(f"Registry GCP enrichment: {enriched} names mapped")
        else:
            _log.info("Registry not built yet — GCP enrichment skipped. Will run after namespace is selected.")
    except Exception as e:
        _log.warning(f"Registry GCP enrichment failed: {e}")

    result = {
        "days":                    days,
        "namespace":               namespace,
        "events_fetched":          len(events),
        "traces_grouped":          len(grouped),
        "traces_used":             trace_count,
        "edges_learned":           len(learned_edges),
        "cloud_trace_edges":       cloud_trace_edge_count,
        "span_edges":              span_edge_count,
        "timestamp_fallback_edges": fallback_edge_count,
    }
    _log.info(
        f"Bootstrap complete: traces_used={trace_count}/{len(grouped)} "
        f"edges_learned={len(learned_edges)} "
        f"cloud_trace={cloud_trace_edge_count} span={span_edge_count} fallback={fallback_edge_count}"
    )
    return result


def auto_bootstrap_dependency_graph(
    days: int = 30,
    namespace: str = "",
    limit: int = 5000,
    max_age_hours: int = 24,
    force: bool = False,
    project_id: str | None = None,
    workers: int = 10,
) -> dict[str, Any]:
    should_run, reason = should_refresh_bootstrap(max_age_hours=max_age_hours)
    if not force and not should_run:
        _log.info(f"Bootstrap skipped: {reason}")
        return {"skipped": True, "reason": reason, "meta": load_bootstrap_meta()}

    _log.info(f"Bootstrap triggered: {reason}")
    result = bootstrap_dependency_graph(
        days=days, namespace=namespace, limit=limit, project_id=project_id, workers=workers,
    )
    mark_bootstrap_completed(days=days, namespace=namespace, result=result)
    return {"skipped": False, "reason": reason, "result": result}


def format_bootstrap_result(result: dict[str, Any]) -> str:
    return "\n".join([
        "# Dependency Graph Bootstrap Result",
        "",
        f"- Days scanned:            {result.get('days')}",
        f"- Namespace:               {result.get('namespace')}",
        f"- Events fetched:          {result.get('events_fetched')}",
        f"- Traces grouped:          {result.get('traces_grouped')}",
        f"- Traces used:             {result.get('traces_used')}",
        f"- Edges learned:           {result.get('edges_learned')}",
        f"- Cloud Trace span edges:  {result.get('cloud_trace_edges', 0)}",
        f"- Span parent/child edges: {result.get('span_edges', 0)}",
        f"- Timestamp fallback edges:{result.get('timestamp_fallback_edges', 0)}",
    ])
