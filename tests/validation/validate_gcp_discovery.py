#!/usr/bin/env python3
"""
Validate GCP Name Discovery

Run after setup_fresh.py to verify that discovered GCP names are correct.
Tests each name by querying for logs and reporting success/failure.

Usage:
  python scripts/validate_gcp_discovery.py --namespace production
  python scripts/validate_gcp_discovery.py --namespace production --service order-service
"""

import sys
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description="Validate discovered GCP service names")
    parser.add_argument("--namespace", default="production", help="Kubernetes namespace")
    parser.add_argument("--service", help="Optional: validate only one service")
    args = parser.parse_args()

    print()
    print("=" * 70)
    print(f"  GCP Name Validation for {args.namespace}")
    print("=" * 70)

    from src.pipeline.gcp_name_discovery import validate_discovered_names
    from src.pipeline.service_registry import _all_rows

    # Run validation
    report = validate_discovered_names(args.namespace)

    # Filter if service specified
    if args.service:
        report = {k: v for k, v in report.items() if k == args.service}

    if not report:
        print("\n  [WARN] No services found in registry")
        return

    # Summarize
    print()
    print("=" * 70)
    print("  VALIDATION SUMMARY")
    print("=" * 70)

    total_services = len(report)
    services_with_logs = 0
    services_without_logs = 0
    services_with_errors = 0

    for canonical, data in report.items():
        results = data.get("validation_results", {})
        has_verified = any(r.get("status") == "VERIFIED" for r in results.values())
        if has_verified:
            services_with_logs += 1
        elif any("ERROR" in str(r.get("status", "")) for r in results.values()):
            services_with_errors += 1
        else:
            services_without_logs += 1

    print(f"\n  Total services in registry: {total_services}")
    print(f"    [OK]   Services with verified logs: {services_with_logs}")
    print(f"    [NONE] Services without recent logs: {services_without_logs}")
    print(f"    [ERR]  Services with query errors: {services_with_errors}")

    print()
    print("=" * 70)
    if services_with_errors > 0:
        print("  [WARN] Some validations had errors — check GCP credentials and quotas")
    elif services_without_logs > 0:
        print("  [INFO] Some services have no recent logs (normal if not in use)")
    else:
        print("  [OK]   All services validated successfully!")
    print("=" * 70)
    print()


if __name__ == "__main__":
    main()
