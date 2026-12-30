"""
clean_slate.py
==============
Deletes all stale cache, artifacts, and generated data so you can
start fresh with new data.

What gets deleted:
  - LangGraph checkpoint database (stale graph state)
  - Service registry (old component mappings)
  - Dependency map cache (stale edges)
  - RCA history (old reports)
  - Vector memory / FAISS index (old incident embeddings)
  - UI sessions (stale session state)
  - T0 detection logs
  - Incident memory history
  - Causal graph edges
  - Routing metrics observability log
  - Repo tree cache (stale GitLab TOC)

What is KEPT (never deleted):
  - config/service_repos.json       (your GitLab repo URL mappings)
  - config/incident_config.json     (signal weights, thresholds)
  - config/registry_exclude.json    (infra deployment exclusions)
  - config/service_thresholds/      (per-service overrides)
  - config/environment_registry.json
  - artifacts/entity_memory/        (manual alias corrections)
  - artifacts/user_memory/          (user preferences + environment context)
  - artifacts/feedback/             (user RCA feedback)
  - .env                            (credentials and config)

Usage:
  python scripts/clean_slate.py
"""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# ── Files to delete ───────────────────────────────────────────────────────────
FILES = [
    "cache/checkpoints/incident_graph.sqlite",
    "data/service_registry.json",
    "cache/service_map/dependency_map.json",
    "artifacts/vector_memory/incident.index",
    "artifacts/vector_memory/incident_meta.json",
    "artifacts/causal_graph/causal_edges.json",
    "artifacts/incident_memory/history.jsonl",
    "artifacts/observability/routing_metrics.jsonl",
    "src/logs/knowledge_graph.log",
]

# ── Directories to clear (delete contents, keep the directory) ────────────────
DIRS_TO_CLEAR = [
    "artifacts/rca_history",
    "artifacts/ui_sessions",
    "artifacts/remediation_memory",
    "logs/t0",
    "src/cache/repo_trees",
]

# ── Directories to ensure exist after cleanup ─────────────────────────────────
DIRS_TO_ENSURE = [
    "cache/checkpoints",
    "cache/service_map",
    "data",
    "artifacts/rca_history",
    "artifacts/vector_memory",
    "artifacts/ui_sessions",
    "artifacts/remediation_memory",
    "artifacts/causal_graph",
    "artifacts/incident_memory",
    "artifacts/observability",
    "logs/t0",
    "src/cache/repo_trees",
]


def main():
    print("=" * 60)
    print("RCA Management — Clean Slate")
    print("=" * 60)
    print()

    deleted_files = 0
    deleted_dirs = 0
    skipped = 0

    # Delete individual files
    print("Deleting stale files...")
    for rel in FILES:
        path = ROOT / rel
        if path.exists():
            path.unlink()
            print(f"  deleted  {rel}")
            deleted_files += 1
        else:
            print(f"  skip     {rel}  (not found)")
            skipped += 1

    print()

    # Clear directory contents
    print("Clearing stale directories...")
    for rel in DIRS_TO_CLEAR:
        path = ROOT / rel
        if path.exists():
            count = 0
            for item in path.iterdir():
                if item.is_file():
                    item.unlink()
                    count += 1
                elif item.is_dir():
                    shutil.rmtree(item)
                    count += 1
            print(f"  cleared  {rel}  ({count} items removed)")
            deleted_dirs += count
        else:
            print(f"  skip     {rel}  (not found)")
            skipped += 1

    print()

    # Recreate required empty directories
    print("Recreating required directories...")
    for rel in DIRS_TO_ENSURE:
        path = ROOT / rel
        path.mkdir(parents=True, exist_ok=True)
        print(f"  ok       {rel}")

    print()
    print("=" * 60)
    print(f"Done. Deleted {deleted_files} files, {deleted_dirs} dir items.")
    print()
    print("Preserved (not touched):")
    print("  config/service_repos.json")
    print("  config/incident_config.json")
    print("  config/registry_exclude.json")
    print("  artifacts/entity_memory/")
    print("  artifacts/user_memory/")
    print("  artifacts/feedback/")
    print("  .env")
    print()
    print("Next step: run  python scripts/setup_fresh.py")
    print("=" * 60)


if __name__ == "__main__":
    # Confirm before deleting
    if "--yes" not in sys.argv:
        print("This will delete all cache, registry, RCA history, and vector memory.")
        print("Config files and user data will be preserved.")
        print()
        answer = input("Continue? (yes/no): ").strip().lower()
        if answer != "yes":
            print("Aborted.")
            sys.exit(0)
    main()
