#!/usr/bin/env python3
"""
Bootstrap Dependency Graph
===========================
Discovers service-to-service dependencies from GCP Cloud Trace data.

Run this AFTER setup_fresh.py has completed (to avoid GCP 429 rate limits).

Usage:
    python scripts/bootstrap_deps.py
    python scripts/bootstrap_deps.py --namespace production --days 30
    python scripts/bootstrap_deps.py --days 7 --force

This:
1. Queries GCP Cloud Trace for the last N days
2. Extracts caller→callee edges from trace spans
3. Saves to dependency_map.json + syncs to service registry
4. Results visible in Service Config UI → Dependencies section

Alternatively, use the UI button: Service Config → select service → "Discover from GCP traces"
"""
import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    parser = argparse.ArgumentParser(description="Bootstrap service dependency graph from GCP traces")
    parser.add_argument("--namespace", default="production", help="K8s namespace (default: production)")
    parser.add_argument("--days", type=int, default=30, help="Days of trace history to query (default: 30)")
    parser.add_argument("--limit", type=int, default=5000, help="Max trace events to fetch (default: 5000)")
    parser.add_argument("--workers", type=int, default=5, help="Parallel workers (default: 5)")
    parser.add_argument("--force", action="store_true", help="Force re-run even if recently bootstrapped")
    args = parser.parse_args()

    print("=" * 60)
    print("  Dependency Graph Bootstrap")
    print(f"  Namespace: {args.namespace}")
    print(f"  Days: {args.days}")
    print(f"  Limit: {args.limit} events")
    print(f"  Workers: {args.workers}")
    print("=" * 60)
    print()

    try:
        from src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph import (
            auto_bootstrap_dependency_graph,
        )

        result = auto_bootstrap_dependency_graph(
            days=args.days,
            namespace=args.namespace,
            limit=args.limit,
            max_age_hours=1 if args.force else 24,
            force=args.force,
            workers=args.workers,
        )

        if result.get("skipped"):
            print(f"  [SKIPPED] {result.get('reason', 'recently bootstrapped')}")
            print(f"  Use --force to override.")
        else:
            r = result.get("result", {})
            print(f"  [OK] Bootstrap complete!")
            print(f"  Events fetched:  {r.get('events_fetched', 0)}")
            print(f"  Traces grouped:  {r.get('traces_grouped', 0)}")
            print(f"  Traces used:     {r.get('traces_used', 0)}")
            print(f"  Edges learned:   {r.get('edges_learned', 0)}")
            print(f"    Cloud Trace:   {r.get('cloud_trace_edges', 0)}")
            print(f"    Span edges:    {r.get('span_edges', 0)}")
            print(f"    Fallback:      {r.get('timestamp_fallback_edges', 0)}")

        print()
        print("  Dependencies are now visible in:")
        print("    - Service Config UI → select service → Dependencies")
        print("    - data/service_registry.json → services.*.dependencies")
        print()

    except Exception as e:
        print(f"  [ERROR] {e}")
        print()
        print("  Common fixes:")
        print("    - Check GCP credentials: gcloud auth application-default login")
        print("    - Check GCP_PROJECTS env var is set")
        print("    - Run setup_fresh.py first to build the service registry")
        sys.exit(1)


if __name__ == "__main__":
    main()
