"""
Bootstrap the service dependency graph from historical GCP traces.

Queries 30 days of GCP Cloud Trace data to discover which service calls which,
then saves the result to cache/service_map/dependency_map.json.

Run this:
  - First time setup (after setup_fresh.py)
  - When new services are deployed and you want to discover their dependencies
  - When the dependency map is stale or empty

Usage:
  python scripts/bootstrap_dependency_graph.py
  python scripts/bootstrap_dependency_graph.py --days 7
  python scripts/bootstrap_dependency_graph.py --force
  python scripts/bootstrap_dependency_graph.py --namespace production --days 30
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph import (
    auto_bootstrap_dependency_graph,
    format_bootstrap_result,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bootstrap dependency graph from historical GCP traces/logs."
    )
    parser.add_argument("--days",          type=int,  default=30,        help="Historical days to scan (default: 30).")
    parser.add_argument("--namespace",     type=str,  default="production", help="Kubernetes namespace (default: production).")
    parser.add_argument("--limit",         type=int,  default=5000,      help="Max trace events to fetch (default: 5000).")
    parser.add_argument("--max-age-hours", type=int,  default=24,        help="Skip rebuild if map is fresher than this (default: 24h).")
    parser.add_argument("--workers",       type=int,  default=10,        help="Parallel workers for trace resolution (default: 10).")
    parser.add_argument("--project-id",    type=str,  default=None,      help="GCP project ID (uses GCP_PROJECTS from .env if omitted).")
    parser.add_argument("--force",         action="store_true",           help="Force rebuild even if map is fresh.")
    args = parser.parse_args()

    print(f"Bootstrapping dependency graph (days={args.days}, namespace={args.namespace}, force={args.force})")
    print("This queries GCP Cloud Trace — may take 1-2 minutes...\n")

    output = auto_bootstrap_dependency_graph(
        days=args.days,
        namespace=args.namespace,
        limit=args.limit,
        max_age_hours=args.max_age_hours,
        force=args.force,
        project_id=args.project_id,
        workers=args.workers,
    )

    if output.get("skipped"):
        print("# Bootstrap Skipped")
        print(output.get("reason"))
        print("\nUse --force to rebuild anyway.")
    else:
        print(format_bootstrap_result(output.get("result", {})))


if __name__ == "__main__":
    main()
