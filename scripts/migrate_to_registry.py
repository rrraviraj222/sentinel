#!/usr/bin/env python3
"""
One-time migration: Import thresholds and dependencies into the service registry.

Reads from:
  - config/service_thresholds/*.json → registry[ns].services[svc].baselines + thresholds
  - cache/service_map/dependency_map.json → registry[ns].services[svc].dependencies

Run once:
  python scripts/migrate_to_registry.py
"""
import json
from pathlib import Path

REGISTRY_PATH = Path("data/service_registry.json")
THRESHOLD_DIR = Path("config/service_thresholds")
DEP_MAP_PATH = Path("cache/service_map/dependency_map.json")


def main():
    if not REGISTRY_PATH.exists():
        print("[ERROR] Registry not found at", REGISTRY_PATH)
        return

    reg = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    changes = 0

    # ── 1. Migrate thresholds ─────────────────────────────────────────────────
    if THRESHOLD_DIR.exists():
        for threshold_file in THRESHOLD_DIR.glob("*.json"):
            service_name = threshold_file.stem
            data = json.loads(threshold_file.read_text(encoding="utf-8"))
            baselines = data.get("_baselines", {})
            thresholds = {k: v for k, v in data.items() if not k.startswith("_") and isinstance(v, (int, float))}

            if not baselines and not thresholds:
                continue

            # Find service in registry
            found = False
            for ns_name, ns_data in reg.items():
                if not isinstance(ns_data, dict) or "services" not in ns_data:
                    continue
                services = ns_data.get("services", {})
                if service_name in services:
                    svc = services[service_name]
                    if not svc.get("baselines"):
                        svc["baselines"] = baselines
                        changes += 1
                    if not svc.get("thresholds"):
                        svc["thresholds"] = thresholds
                        changes += 1
                    found = True
                    print(f"  [OK] {service_name}: baselines + thresholds migrated")
                    break

            if not found:
                print(f"  [SKIP] {service_name}: not found in registry")

    # ── 2. Migrate dependencies ───────────────────────────────────────────────
    if DEP_MAP_PATH.exists():
        dep_map = json.loads(DEP_MAP_PATH.read_text(encoding="utf-8"))
        dep_services = dep_map.get("services", {})

        for svc_name, svc_dep_data in dep_services.items():
            deps = svc_dep_data.get("dependencies", [])
            if not deps:
                continue

            # Build upstream list
            upstream = [
                {
                    "service": d.get("target_service", ""),
                    "call_type": d.get("call_type", "unknown"),
                    "endpoints": d.get("endpoints", []),
                    "confidence": d.get("confidence", 0.5),
                }
                for d in deps
                if d.get("target_service")
            ]

            # Find downstream (services that call this one)
            downstream = []
            for other_svc, other_data in dep_services.items():
                if other_svc == svc_name:
                    continue
                for edge in other_data.get("dependencies", []):
                    if edge.get("target_service") == svc_name:
                        downstream.append({
                            "service": other_svc,
                            "call_type": edge.get("call_type", "unknown"),
                            "endpoints": edge.get("endpoints", []),
                        })

            # Find service in registry and save
            for ns_name, ns_data in reg.items():
                if not isinstance(ns_data, dict) or "services" not in ns_data:
                    continue
                services = ns_data.get("services", {})
                if svc_name in services:
                    svc = services[svc_name]
                    if not svc.get("dependencies"):
                        svc["dependencies"] = {
                            "upstream": upstream,
                            "downstream": downstream,
                        }
                        changes += 1
                        print(f"  [OK] {svc_name}: {len(upstream)} upstream, {len(downstream)} downstream")
                    break

    # ── Save ──────────────────────────────────────────────────────────────────
    if changes > 0:
        REGISTRY_PATH.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n[DONE] {changes} changes written to {REGISTRY_PATH}")
    else:
        print("\n[INFO] Nothing to migrate — registry already up to date.")


if __name__ == "__main__":
    main()
