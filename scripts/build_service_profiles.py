"""
Build Service Profiles
=======================
Generates product.md, tech.md, structure.md for all services in the registry.
Only rebuilds profiles that are stale (new commits since last build).

Usage:
  python scripts/build_service_profiles.py
  python scripts/build_service_profiles.py --service planoutcomereporting
  python scripts/build_service_profiles.py --force  # rebuild all regardless of staleness
  python scripts/build_service_profiles.py --max-services 10

Designed to run as a scheduled CI job (weekly or nightly).
"""

import sys
import time
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def parse_args():
    p = argparse.ArgumentParser(description="Build service profiles for code agent context")
    p.add_argument("--service", default="", help="Build profile for a specific service only")
    p.add_argument("--force", action="store_true", help="Force rebuild all profiles")
    p.add_argument("--max-services", type=int, default=50, help="Max services to profile")
    p.add_argument("--delay", type=float, default=2.0, help="Seconds between services (rate limit protection)")
    return p.parse_args()


def main():
    args = parse_args()

    from src.pipeline.service_profiler import build_profile, get_or_build_profile, _has_new_commits, _load_cached
    from src.integrations.gitlab.gitlab import _load_service_map

    print("=" * 60)
    print("  Service Profile Builder")
    print("=" * 60)

    # Single service mode
    if args.service:
        print(f"\n  Building profile for: {args.service}")
        result = build_profile(args.service, force=args.force)
        if result:
            print(f"  [OK] Profile built: cache/service_profiles/{args.service}/")
        else:
            print(f"  [WARN] Could not build profile (repo not found?)")
        return

    # All services mode
    service_map = _load_service_map()
    if not service_map:
        print("  [WARN] No services in service_repos.json")
        return

    # Filter to services with repos (skip CI/CD repos, shared libs, etc.)
    cicd_suffixes = ("-ci", "-cd", "-deploy", "-helm", "-monitoring", "-e2e")
    services = [
        name for name in service_map.keys()
        if not any(name.endswith(s) for s in cicd_suffixes)
        and not name.startswith("_")
        and service_map[name].get("repo_url")
    ][:args.max_services]

    print(f"\n  Services to profile: {len(services)} (max={args.max_services})")
    print()

    built = 0
    skipped = 0
    failed = 0

    for i, service_name in enumerate(services, 1):
        cached = _load_cached(service_name)

        # Skip if cache is fresh and no new commits (unless --force)
        if cached and not args.force:
            if not _has_new_commits(service_name, cached):
                skipped += 1
                print(f"  [{i}/{len(services)}] {service_name:40s} SKIP (no new commits)")
                continue

        print(f"  [{i}/{len(services)}] {service_name:40s} BUILDING...", end=" ", flush=True)
        start = time.time()

        result = build_profile(service_name, force=args.force)

        elapsed = time.time() - start
        if result:
            built += 1
            print(f"OK ({elapsed:.1f}s)")
        else:
            failed += 1
            print(f"FAILED ({elapsed:.1f}s)")

        # Rate limit protection
        if args.delay > 0:
            time.sleep(args.delay)

    print()
    print("=" * 60)
    print(f"  Results: {built} built, {skipped} skipped, {failed} failed")
    print("=" * 60)


if __name__ == "__main__":
    main()
