"""
setup_fresh.py
==============
Run this after clean_slate.py (or after a fresh clone) to rebuild
everything needed before starting the app.

Steps:
  1. Check AWS credentials are valid
  2. Check K8s connectivity
  3. Create runtime directories + discover namespaces from K8s
  4. Build service registry (K8s deployments + GitLab mappings)
  5. Bootstrap dependency graph (30 days of GCP traces)
  6. Wait for background component enrichment to finish
  7. Enrich metric profiles (discovers GMP queries per service)
  8. Verify metrics are working
  9. Run routing evaluation (checks LLM intent router accuracy)
  10. Print final status

Usage:
  python scripts/setup_fresh.py

Options:
  --namespace production     Override namespace (default: production)
  --skip-routing          Skip routing evaluation (faster)
  --skip-metrics          Skip metric enrichment (faster, metrics will be discovered on demand)
  --max-services 50       Max services to enrich metrics for (default: 50)
"""

import sys
import os
import re
import time
import json
import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.core.config import DEFAULT_NAMESPACE


def _resolve_default_namespace() -> str:
    """
    Follow the same resolution order as environment_context_node:
    1. DEFAULT_NAMESPACE from config.py (reads .env)
    2. First namespace in config/environment_registry.json
    3. Hard fallback empty string (user must pass --namespace)
    """
    if DEFAULT_NAMESPACE:
        return DEFAULT_NAMESPACE

    reg_path = ROOT / "config" / "environment_registry.json"
    if reg_path.exists():
        try:
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
            for region_data in reg.get("regions", {}).values():
                for cluster_data in region_data.get("clusters", {}).values():
                    namespaces = cluster_data.get("namespaces", [])
                    if namespaces:
                        return namespaces[0]
        except Exception:
            pass

    return ""


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--namespace",    default=_resolve_default_namespace())
    p.add_argument("--skip-routing", action="store_true")
    p.add_argument("--skip-metrics", action="store_true")
    p.add_argument("--max-services", type=int, default=50)
    return p.parse_args()


def header(text):
    print()
    print("=" * 60)
    print(f"  {text}")
    print("=" * 60)


def ok(msg):   print(f"  [OK]   {msg}")
def warn(msg): print(f"  [WARN] {msg}")
def fail(msg): print(f"  [FAIL] {msg}")
def info(msg): print(f"         {msg}")


# -- Step 1: AWS credentials --------------------------------------------------

def check_aws_credentials():
    header("Step 1 - AWS Credentials")
    try:
        import boto3
        sts = boto3.client("sts")
        identity = sts.get_caller_identity()
        ok(f"Authenticated as {identity.get('Arn', 'unknown')}")
        return True
    except Exception as e:
        fail(f"AWS credentials invalid or expired: {e}")
        info("Run:  gimme-aws-creds --profile bedrock")
        return False


# -- Step 2: K8s connectivity -------------------------------------------------

def check_k8s(namespace):
    header("Step 2 - Kubernetes Connectivity")
    try:
        from src.integrations.kubernetes.kubernetes import _get_apps, _ns
        result = _get_apps().list_namespaced_deployment(namespace=_ns(namespace))
        count = len(result.items)
        ok(f"Connected -- {count} deployments found in {namespace}")
        return True
    except Exception as e:
        fail(f"K8s connection failed: {e}")
        info("Run:  aws eks update-kubeconfig --name <cluster> --region <region>")
        return False


# -- Step 3: Create runtime directories --------------------------------------

def create_runtime_dirs():
    header("Step 3 - Runtime Directories")
    dirs = [
        "cache/checkpoints",
        "cache/service_map",
        "cache/topology",
        "data",
        "logs/app",
        "logs/gcp_raw",
        "logs/t0",
        "logs/t0_detector",
        "artifacts/audit",
        "artifacts/causal_graph",
        "artifacts/entity_memory",
        "artifacts/environment_memory",
        "artifacts/feedback",
        "artifacts/incident_memory",
        "artifacts/metric_discovery",
        "artifacts/observability",
        "artifacts/rca_history",
        "artifacts/remediation_memory",
        "artifacts/ui_sessions",
        "artifacts/user_memory",
        "artifacts/vector_memory",
        "src/cache/repo_trees",
        "config/service_thresholds",
    ]
    created = []
    for d in dirs:
        path = ROOT / d
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
            created.append(d)
    if created:
        ok(f"Created {len(created)} missing directories")
        for d in created:
            info(d)
    else:
        ok("All runtime directories already exist")

    # Bootstrap environment_registry.json from live K8s
    # Discovers real namespaces from the connected cluster automatically.
    try:
        from src.graph.nodes.environment_resolution_node import _load_env_registry
        registry = _load_env_registry()
        if registry and registry.get("regions"):
            import json as _json
            all_ns = []
            for r in registry.get("regions", {}).values():
                for c in r.get("clusters", {}).values():
                    all_ns.extend(c.get("namespaces", []))
            ok(f"Environment registry built: {len(all_ns)} namespace(s) \u2014 {all_ns}")
        else:
            warn("Could not discover namespaces from K8s \u2014 app will ask on first query")
    except Exception as e:
        warn(f"Environment registry build failed: {e}")
    return True


# -- Step 4: Build service registry -------------------------------------------

def build_registry(namespace):
    header("Step 4 - Build Service Registry")
    try:
        from src.pipeline.service_registry import build_registry as _build
        ns_data = _build(namespace, force=True)
        count = len(ns_data.get("services", {}))
        ok(f"Registry built -- {count} services in {namespace}")
        info("Background component enrichment started (runs ~60s)")

        # Sync user edits from S3 AFTER build (merge user-edited fields into fresh data)
        try:
            from src.pipeline.registry_s3 import sync_registry
            if sync_registry():
                ok("Merged user edits from S3 (GCP names, GitLab mappings)")
        except Exception as e:
            info(f"S3 sync skipped: {e}")

        # Upload merged result to S3
        try:
            from src.pipeline.registry_s3 import upload_registry
            if upload_registry():
                ok("Registry saved to S3")
        except Exception:
            pass

        return True
    except Exception as e:
        fail(f"Registry build failed: {e}")
        return False


# -- Step 4.5: Discover GCP Names from Logs --------------------------------

def discover_gcp_names(namespace):
    header("Step 4.5 - Discover GCP Names")
    info("Querying GCP logs to discover service names (non-blocking, runs in background)...")
    try:
        from src.pipeline.gcp_name_discovery import auto_discover_gcp_names
        result = auto_discover_gcp_names(namespace, background=True)
        if result.get("started"):
            ok(f"Background discovery started")
            info(f"Will discover GCP names for up to {result.get('services_found', 0)} services")
            info("Registry will be automatically updated as discovery completes")
        else:
            warn(f"GCP discovery could not start: {result.get('reason')}")
            info("GCP names can be discovered on-demand during investigations")
        return True
    except Exception as e:
        warn(f"GCP discovery failed: {e}")
        info("Non-fatal — GCP names will be discovered on-demand during investigations")
        return True  # non-fatal


# -- Step 5: Bootstrap dependency graph --------------------------------------

def bootstrap_dependency_graph(namespace):
    header("Step 5 - Bootstrap Dependency Graph")
    info("Querying 30 days of GCP Cloud Trace to discover service dependencies...")
    info("This is skipped if the map was built in the last 24 hours.")
    try:
        from src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph import (
            auto_bootstrap_dependency_graph, format_bootstrap_result,
        )
        output = auto_bootstrap_dependency_graph(
            days=30, namespace=namespace, limit=5000, max_age_hours=24, force=False,
        )
        if output.get("skipped"):
            ok(f"Dependency map is fresh -- skipped ({output.get('reason', '')})")
        else:
            result = output.get("result", {})
            edges = result.get("edges_discovered", 0)
            services = result.get("services_discovered", 0)
            ok(f"Dependency map built -- {services} services, {edges} edges")
        return True
    except Exception as e:
        warn(f"Dependency graph bootstrap failed: {e}")
        info("Non-fatal -- map will be built on-demand during first investigation")
        return True  # non-fatal


# -- Step 6: Wait for component enrichment ------------------------------------

def wait_for_components(namespace, timeout=90):
    header("Step 6 - Component Enrichment")
    info(f"Waiting up to {timeout}s for background enrichment...")

    registry_path = ROOT / "data" / "service_registry.json"
    start = time.time()

    while time.time() - start < timeout:
        time.sleep(5)
        try:
            reg = json.loads(registry_path.read_text(encoding="utf-8"))
            services = reg.get(namespace, {}).get("services", {})
            enriched = [n for n, r in services.items() if r.get("components")]
            if enriched:
                ok(f"{len(enriched)} services have components map populated")
                example_comps = list(services[enriched[0]]["components"].keys())[:3]
                info(f"Example: {enriched[0]} -> {example_comps}")
                return True
        except Exception:
            pass

        elapsed = int(time.time() - start)
        print(f"  waiting... {elapsed}s", end="\r")

    warn("Component enrichment did not complete within timeout")
    info("Non-fatal -- components will be discovered on-demand during investigations")
    info("Run manually: python -c \"from src.pipeline.service_registry import enrich_components; enrich_components('production')\"")
    return True  # non-fatal


# -- Step 7a: Discover all metrics per service from GMP ----------------------

def discover_metrics(namespace, max_services):
    header("Step 7a - Discover GMP Metrics")
    info(f"Probing GMP for all metrics per service (up to {max_services} services)...")
    info("This finds what metrics actually exist -- no hardcoded metric names")
    try:
        import subprocess
        result = subprocess.run(
            [sys.executable, "scripts/discover_all_metrics.py",
             "--namespace", namespace,
             "--max-services", str(max_services),
             "--sample-services", "0"],
            capture_output=True, cwd=str(ROOT),
        )
        raw = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        output = re.sub(r"[^\x00-\x7F]+", "", raw).strip()
        map_path = ROOT / "artifacts" / "metric_discovery" / "service_metrics_map.json"
        if map_path.exists():
            import json as _json
            data = _json.loads(map_path.read_text(encoding="utf-8"))
            services_with_metrics = sum(1 for m in data.get("services", {}).values() if m)
            ok(f"Discovered metrics for {services_with_metrics} services -> {map_path.name}")
        else:
            warn("service_metrics_map.json not written -- GMP may be unreachable")
            info("Metric profiles will fall back to K8s infrastructure metrics only")
        return True
    except Exception as e:
        warn(f"Metric discovery failed: {e}")
        info("Non-fatal -- metric profiles will use K8s infrastructure metrics")
        return True  # non-fatal


# -- Step 7b: Enrich metric profiles from discovery map ----------------------

def enrich_metrics(namespace, max_services):
    header("Step 7b - Enrich Metric Profiles")
    info(f"Building GMP query profiles for up to {max_services} services...")
    info("LLM classifies discovered metrics, validates queries against live GMP")
    try:
        from src.pipeline.service_registry import enrich_observability
        count = enrich_observability(namespace, max_services=max_services)
        ok(f"Enriched {count} services with validated GMP queries")
        return True
    except Exception as e:
        fail(f"Metric enrichment failed: {e}")
        info("Metrics will be discovered on-demand during investigations")
        return True  # non-fatal


# -- Step 8: Verify metrics ---------------------------------------------------

def verify_metrics(namespace):
    header("Step 8 - Verify Metrics")
    try:
        from src.pipeline.service_registry import _load
        reg = _load()
        services = reg.get(namespace, {}).get("services", {})
        enriched = [
            (name, row["observability"]["metric_profile"])
            for name, row in services.items()
            if row.get("observability", {}).get("metric_profile", {}).get("source") == "gmp_validated"
        ]
        if enriched:
            ok(f"{len(enriched)} services have validated GMP metric profiles")
            for name, profile in enriched[:3]:
                # Show whatever metric categories were actually discovered
                signals = [k.replace('_query', '') for k in profile
                           if k.endswith('_query') and profile.get(k)]
                info(f"{name}: {', '.join(signals)}")
        else:
            warn("No validated metric profiles found yet")
            info("Metrics will be discovered on first investigation")
        return True
    except Exception as e:
        warn(f"Could not verify metrics: {e}")
        return True  # non-fatal


# -- Step 9: Routing evaluation -----------------------------------------------

def run_routing_eval():
    header("Step 9 - Routing Evaluation")
    info("Testing LLM intent router accuracy against 25 test cases...")
    try:
        import subprocess
        result = subprocess.run(
            [sys.executable, "scripts/evaluate_routing.py"],
            capture_output=True,
            cwd=str(ROOT),
        )
        # Decode bytes manually to handle Windows cp1252 / emoji issues
        raw = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        # Strip non-ASCII characters (emoji etc.) that break Windows console
        output = re.sub(r"[^\x00-\x7F]+", "", raw).strip()
        if result.returncode == 0:
            ok("Routing accuracy >= 80%")
        else:
            warn("Routing accuracy below 80% -- check AWS credentials and retry")
        for line in output.splitlines()[-5:]:
            if line.strip():
                info(line)
        return result.returncode == 0
    except Exception as e:
        warn(f"Routing eval failed: {e}")
        return False


# -- Final summary -------------------------------------------------------------

def print_summary(results):
    header("Setup Summary")
    all_ok = True
    for step, passed in results.items():
        status = "[OK]  " if passed else "[WARN]"
        print(f"  {status} {step}")
        if not passed:
            all_ok = False

    print()
    if all_ok:
        print("  Everything is ready. Start the app with:")
        print()
        print("    venv\\Scripts\\streamlit run incident_app.py")
    else:
        print("  Some steps had warnings. Check output above.")
        print("  Non-fatal warnings will not prevent the app from running.")
        print()
        print("  Start the app with:")
        print()
        print("    venv\\Scripts\\streamlit run incident_app.py")
    print()
    print("=" * 60)


# -- Main ---------------------------------------------------------------------

def main():
    args = parse_args()
    namespace = args.namespace

    print()
    print("=" * 60)
    print("  RCA Management -- Fresh Setup")
    print(f"  Namespace: {namespace}")
    print("=" * 60)

    results = {}

    # Step 1 -- AWS (blocking)
    results["AWS credentials"] = check_aws_credentials()
    if not results["AWS credentials"]:
        print()
        print("  Cannot continue without valid AWS credentials.")
        print("  Run:  gimme-aws-creds --profile bedrock")
        sys.exit(1)

    # Step 2 -- K8s (blocking)
    results["K8s connectivity"] = check_k8s(namespace)
    if not results["K8s connectivity"]:
        print()
        print("  Cannot build registry without K8s access.")
        sys.exit(1)

    # Step 3 -- Runtime directories (always runs, never fails)
    results["Runtime directories"] = create_runtime_dirs()

    # Step 4 -- Registry build (blocking)
    results["Service registry"] = build_registry(namespace)
    if not results["Service registry"]:
        print()
        print("  Registry build failed. Cannot continue.")
        sys.exit(1)

    # Step 4.5 -- Discover GCP names (non-blocking, background)
    results["GCP name discovery"] = discover_gcp_names(namespace)

    # Step 5 -- REMOVED: Dependency graph bootstrap now runs separately
    # Run: python scripts/bootstrap_deps.py --namespace production
    # Or use the UI: Service Config → Dependencies → "Discover from GCP traces"

    # Step 6 -- Component enrichment (non-blocking wait)
    results["Component enrichment"] = wait_for_components(namespace)

    # Step 7a -- Discover all GMP metrics (optional)
    if not args.skip_metrics:
        results["Metric discovery"] = discover_metrics(namespace, args.max_services)
    else:
        info("Skipping metric discovery (--skip-metrics)")
        results["Metric discovery"] = True

    # Step 7b -- Enrich metric profiles (optional)
    if not args.skip_metrics:
        results["Metric profiles"] = enrich_metrics(namespace, args.max_services)
    else:
        info("Skipping metric enrichment (--skip-metrics)")
        results["Metric profiles"] = True

    # Step 8 -- Verify metrics
    results["Metric verification"] = verify_metrics(namespace)

    # Step 9 -- Routing eval (optional)
    if not args.skip_routing:
        results["Routing evaluation"] = run_routing_eval()
    else:
        info("Skipping routing evaluation (--skip-routing)")
        results["Routing evaluation"] = True

    print_summary(results)


if __name__ == "__main__":
    main()
