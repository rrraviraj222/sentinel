"""
Bootstrap Service Dependencies from BigQuery
==============================================
Discovers service-to-service dependencies using span parent-child relationships
from the _AllLogs BigQuery table. Faster and more complete than Cloud Trace API
(no rate limits, covers longer time ranges).

Output: Updates service_registry.json with discovered dependencies.

Usage:
    python scripts/bootstrap_deps_bq.py
    python scripts/bootstrap_deps_bq.py --namespace production --days 7
    python scripts/bootstrap_deps_bq.py --namespace production --days 1 --dry-run
"""
import sys
import json
import time
from pathlib import Path
from datetime import datetime, timezone
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).parent.parent))
from dotenv import load_dotenv
load_dotenv()

from src.core.config import GCP_PROJECTS, BQ_DATASET, BQ_TABLE

REGISTRY_PATH = Path("data/service_registry.json")


def _infer_call_type(endpoint: str) -> str:
    """Infer call_type from endpoint path."""
    if not endpoint:
        return "unknown"
    if endpoint.startswith("/") and "." in endpoint and "/" in endpoint[1:]:
        # Pattern: /package.Service/Method → gRPC
        parts = endpoint.strip("/").split("/")
        if len(parts) == 2 and "." in parts[0]:
            return "grpc"
    if endpoint.startswith("http://") or endpoint.startswith("https://"):
        return "http"
    if endpoint.startswith("/") and "." not in endpoint.split("/")[1] if len(endpoint.split("/")) > 1 else True:
        return "http"
    return "grpc"  # Default for /service.Package/Method pattern


def _strip_service_suffix(container: str) -> str:
    """Map container name to canonical service name using registry component index.
    Falls back to returning container as-is if not found in registry."""
    try:
        from src.pipeline.service_registry import _load
        registry = _load()
        for ns_data in registry.values():
            if not isinstance(ns_data, dict) or "services" not in ns_data:
                continue
            for canonical, row in ns_data.get("services", {}).items():
                if container == canonical or container == row.get("k8s_and_prometheus", ""):
                    return canonical
                if container in row.get("components", {}):
                    return canonical
    except Exception:
        pass
    return container


def bootstrap_dependencies_bq(
    namespace: str = "production",
    days: int = 7,
    min_observations: int = 3,
    dry_run: bool = False,
) -> dict:
    """
    Discover all service dependencies from BigQuery span data.

    Returns:
        {
            "edges": [...],
            "services_discovered": int,
            "edges_discovered": int,
            "query_time_s": float,
        }
    """
    project_id = GCP_PROJECTS[0] if GCP_PROJECTS else "my-gcp-project-prod"
    table_ref = f"`{project_id}.{BQ_DATASET}.{BQ_TABLE}`"

    from google.cloud import bigquery

    # Inject IRSA credentials so GCP WIF picks up sentinel role (not node role)
    from src.integrations.gcp.gcp_traces import _inject_irsa_creds
    _inject_irsa_creds()

    client = bigquery.Client(project=project_id)

    print(f"[bootstrap_deps_bq] namespace={namespace} days={days} min_obs={min_observations}")
    print(f"[bootstrap_deps_bq] table={table_ref}")

    # Single query: find ALL caller→callee relationships via span parent-child
    # across ALL services in the namespace
    sql = (
        f"WITH caller_spans AS (\n"
        f"  SELECT\n"
        f"    span_id,\n"
        f"    trace,\n"
        f"    JSON_VALUE(resource.labels, '$.container_name') AS caller_container\n"
        f"  FROM {table_ref}\n"
        f"  WHERE\n"
        f"    JSON_VALUE(resource.labels, '$.namespace_name') = '{namespace}'\n"
        f"    AND span_id IS NOT NULL\n"
        f"    AND timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {days} DAY)\n"
        f"),\n"
        f"callee_spans AS (\n"
        f"  SELECT\n"
        f"    JSON_VALUE(json_payload, '$.ParentId') AS parent_span_id,\n"
        f"    trace,\n"
        f"    JSON_VALUE(resource.labels, '$.container_name') AS callee_container,\n"
        f"    JSON_VALUE(json_payload, '$.RequestPath') AS endpoint,\n"
        f"    trace AS sample_trace\n"
        f"  FROM {table_ref}\n"
        f"  WHERE\n"
        f"    JSON_VALUE(resource.labels, '$.namespace_name') = '{namespace}'\n"
        f"    AND JSON_VALUE(json_payload, '$.ParentId') IS NOT NULL\n"
        f"    AND JSON_VALUE(json_payload, '$.ParentId') != '0000000000000000'\n"
        f"    AND timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {days} DAY)\n"
        f")\n"
        f"SELECT\n"
        f"  cs.caller_container,\n"
        f"  ce.callee_container,\n"
        f"  ce.endpoint,\n"
        f"  COUNT(*) AS observations,\n"
        f"  ANY_VALUE(ce.sample_trace) AS sample_trace_id,\n"
        f"  MIN(ce.trace) AS first_trace,\n"
        f"  MAX(ce.trace) AS last_trace\n"
        f"FROM caller_spans cs\n"
        f"INNER JOIN callee_spans ce ON cs.span_id = ce.parent_span_id AND cs.trace = ce.trace\n"
        f"WHERE cs.caller_container != ce.callee_container\n"
        f"GROUP BY cs.caller_container, ce.callee_container, ce.endpoint\n"
        f"HAVING observations >= {min_observations}\n"
        f"ORDER BY observations DESC"
    )

    print(f"[bootstrap_deps_bq] executing query...")
    t0 = time.time()
    rows = list(client.query(sql).result())
    elapsed = time.time() - t0
    print(f"[bootstrap_deps_bq] query done in {elapsed:.2f}s, {len(rows)} raw edges")

    # Build edge list
    edges = []
    services_seen = set()

    for row in rows:
        caller = row.caller_container
        callee = row.callee_container
        endpoint = row.endpoint or ""
        observations = row.observations
        sample_trace = row.sample_trace_id or ""

        # Skip health checks and internal noise
        if endpoint and "Health/Check" in endpoint:
            continue
        if caller == callee:
            continue

        services_seen.add(caller)
        services_seen.add(callee)

        call_type = _infer_call_type(endpoint)

        # Confidence based on observation count
        if observations >= 100:
            confidence = 0.99
        elif observations >= 50:
            confidence = 0.90
        elif observations >= 20:
            confidence = 0.80
        elif observations >= 10:
            confidence = 0.70
        else:
            confidence = 0.50

        edges.append({
            "from": caller,
            "to": callee,
            "call_type": call_type,
            "endpoints": [endpoint] if endpoint else [],
            "observations": observations,
            "confidence": confidence,
            "source": "bigquery_span_parent_child",
            "sample_trace_id": sample_trace,
            "discovered_at": datetime.now(timezone.utc).isoformat(),
        })

    # Deduplicate: merge edges with same from/to but different endpoints
    merged_edges = {}
    for edge in edges:
        key = (edge["from"], edge["to"])
        if key not in merged_edges:
            merged_edges[key] = {
                "from": edge["from"],
                "to": edge["to"],
                "call_type": edge["call_type"],
                "endpoints": list(edge["endpoints"]),
                "observations": edge["observations"],
                "confidence": edge["confidence"],
                "source": "bigquery_span_parent_child",
                "sample_trace_id": edge["sample_trace_id"],
                "discovered_at": edge["discovered_at"],
            }
        else:
            existing = merged_edges[key]
            # Add new endpoints
            for ep in edge["endpoints"]:
                if ep and ep not in existing["endpoints"]:
                    existing["endpoints"].append(ep)
            # Sum observations, take max confidence
            existing["observations"] += edge["observations"]
            existing["confidence"] = max(existing["confidence"], edge["confidence"])

    final_edges = sorted(merged_edges.values(), key=lambda e: e["observations"], reverse=True)

    print(f"\n[bootstrap_deps_bq] Results:")
    print(f"  Services discovered: {len(services_seen)}")
    print(f"  Edges discovered:    {len(final_edges)}")
    print(f"  Query time:          {elapsed:.2f}s")
    print()

    # Print top edges
    print(f"  {'From':<30} {'To':<30} {'Type':<6} {'Obs':>6} {'Conf':>5} Endpoints")
    print(f"  {'-'*30} {'-'*30} {'-'*6} {'-'*6} {'-'*5} {'-'*40}")
    for edge in final_edges[:30]:
        eps = ", ".join(edge["endpoints"][:2])
        if len(edge["endpoints"]) > 2:
            eps += f" (+{len(edge['endpoints'])-2} more)"
        print(f"  {edge['from']:<30} {edge['to']:<30} {edge['call_type']:<6} {edge['observations']:>6} {edge['confidence']:>5.2f} {eps[:50]}")

    # Write to registry if not dry_run
    if not dry_run and final_edges:
        _update_registry(namespace, final_edges)

    return {
        "edges": final_edges,
        "services_discovered": len(services_seen),
        "edges_discovered": len(final_edges),
        "query_time_s": round(elapsed, 2),
    }


def _update_registry(namespace: str, edges: list[dict]) -> None:
    """Update service_registry.json with discovered dependencies."""
    if not REGISTRY_PATH.exists():
        print("[bootstrap_deps_bq] registry not found, skipping update")
        return

    reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    services = reg.get(namespace, {}).get("services", {})
    if not services:
        print(f"[bootstrap_deps_bq] no services in registry for {namespace}")
        return

    # Build per-service dependency maps
    upstream_map: dict[str, list[dict]] = defaultdict(list)   # service → [services it calls]
    downstream_map: dict[str, list[dict]] = defaultdict(list)  # service → [services that call it]

    for edge in edges:
        caller = edge["from"]
        callee = edge["to"]

        # Try to resolve to canonical service names
        caller_canonical = _strip_service_suffix(caller)
        callee_canonical = _strip_service_suffix(callee)

        upstream_entry = {
            "service": callee,
            "canonical": callee_canonical,
            "call_type": edge["call_type"],
            "endpoints": edge["endpoints"][:5],  # Cap at 5 endpoints
            "confidence": edge["confidence"],
            "observations": edge["observations"],
            "source": "bigquery",
            "sample_trace_id": edge["sample_trace_id"],
        }
        downstream_entry = {
            "service": caller,
            "canonical": caller_canonical,
            "call_type": edge["call_type"],
            "endpoints": edge["endpoints"][:5],
            "confidence": edge["confidence"],
            "observations": edge["observations"],
            "source": "bigquery",
            "sample_trace_id": edge["sample_trace_id"],
        }

        upstream_map[caller_canonical].append(upstream_entry)
        downstream_map[callee_canonical].append(downstream_entry)

    # Update registry
    updated = 0
    for svc_name, svc_data in services.items():
        upstream = upstream_map.get(svc_name, [])
        downstream = downstream_map.get(svc_name, [])

        if upstream or downstream:
            svc_data["dependencies"] = {
                "upstream": sorted(upstream, key=lambda x: x["observations"], reverse=True),
                "downstream": sorted(downstream, key=lambda x: x["observations"], reverse=True),
            }
            updated += 1

    if updated:
        REGISTRY_PATH.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n[bootstrap_deps_bq] Updated {updated} services in registry")

        # S3 sync
        try:
            import threading
            from src.pipeline.registry_s3 import upload_registry
            threading.Thread(target=upload_registry, daemon=True).start()
            print("[bootstrap_deps_bq] S3 sync triggered")
        except Exception:
            pass
    else:
        print("[bootstrap_deps_bq] No services to update")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Bootstrap dependencies from BigQuery")
    parser.add_argument("--namespace", default="production")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--min-obs", type=int, default=3, help="Minimum observations to include edge")
    parser.add_argument("--dry-run", action="store_true", help="Print results without updating registry")
    args = parser.parse_args()

    result = bootstrap_dependencies_bq(
        namespace=args.namespace,
        days=args.days,
        min_observations=args.min_obs,
        dry_run=args.dry_run,
    )

    # Save full results to file
    output_dir = Path("logs/pagination_test")
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = output_dir / f"bq_deps_{ts}.json"
    output_file.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(f"\n  Full results saved: {output_file}")


if __name__ == "__main__":
    main()
