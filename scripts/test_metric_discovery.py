"""Discover metrics for a service from GMP - dynamic, no hardcoded list.

Strategy:
  1. Fetch ALL metric names from GMP (/label/__name__/values)
  2. Exclude known GCP platform metrics (googleapis.com/*)
  3. Probe remaining metrics against the service

Run (PowerShell):
    $env:PYTHONPATH="."; $env:PYTHONIOENCODING="utf-8"; venv\\Scripts\\python scripts\\test_metric_discovery.py --service order-service --namespace production
"""

import argparse
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
import requests
from src.core.config import GCP_PROJECTS, GCLOUD_PATH


def _get_token():
    return subprocess.check_output(
        [GCLOUD_PATH, "auth", "print-access-token"], text=True, stderr=subprocess.DEVNULL
    ).strip()


def _gmp_base(project):
    return f"https://monitoring.googleapis.com/v1/projects/{project}/location/global/prometheus/api/v1"


def fetch_all_metric_names(base, headers):
    """Get all metric names in the project."""
    url = f"{base}/label/__name__/values"
    resp = requests.get(url, headers=headers, timeout=30)
    if resp.status_code == 200:
        return resp.json().get("data", [])
    return []


# Infrastructure metric prefixes that are never app-specific
_INFRA_PREFIXES = (
    # Host / node level
    "node_", "machine_",
    # Prometheus internals
    "prometheus_", "promhttp_",
    # OTel collector internals
    "otelcol_",
    # Redis exporter (infra-level, not app)
    "redis_",
    # Spark executor
    "metrics_executor_", "spark_",
    # K8s controller internals
    "rest_client_", "workqueue_", "leader_election_", "controller_runtime_",
    # Scrape / conntrack / volume
    "scrape_", "net_conntrack_", "volume_manager_",
    # Cost tooling
    "opencost_", "pv_hourly_cost", "pod_pvc_allocation",
    # Go runtime (not app-specific)
    "go_gc_", "go_godebug_", "go_memstats_", "go_sched_", "go_memory_",
    "go_cpu_", "go_threads", "go_goroutines", "go_info",
    # Cluster autoscaler
    "cluster_autoscaler_",
    # Jaeger collector/tracer internals
    "jaeger_",
    # CoreDNS
    "coredns_",
    # Python/Node/JVM generic runtime (not app-specific)
    "python_", "nodejs_", "jvm_",
    # .NET generic runtime
    "process_runtime_dotnet_",
    # Generic process metrics (not app-specific)
    "process_",
    # K8s resource metrics (cluster-wide, not per-service without label filter)
    "kube_node_", "kube_job_", "kube_cronjob_", "kube_daemonset_",
    "kube_statefulset_", "kube_deployment_", "kube_horizontalpodautoscaler_",
    "kube_namespace_", "kube_resourcequota_", "kube_service_",
    "kube_configmap_", "kube_secret_", "kube_endpoint_",
    # EventController / system
    "ec_System_", "ec_Microsoft_",
    # Misc infra
    "etcd_", "apiserver_", "kubelet_", "scheduler_",
    "target_info", "service_selector_labels", "statefulSet_match_labels",
    # AWS CNI / LB controller
    "awscni_", "awslbc_",
    # Cert-manager
    "certmanager_", "certwatcher_",
    # Fluentd / logging infra
    "fluentd_",
    # IAM proxy
    "kube2iam_",
    # Cost tooling
    "kubecost_",
    # .NET generic runtime
    "dotnet_",
    # GCP monitoring internals
    "googlecloudmonitoring_",
    # Go internal (cgo, sync)
    "go_cgo_", "go_sync_",
)

# Substrings that indicate platform/vendor metrics
_INFRA_SUBSTRINGS = (
    "googleapis.com/",
    "_googleapis_com:",
    "googleapis_com:",
    "kubernetes.io/",
    "kubernetes_io:",
    "istio.io/",
    "istio_io:",
    "knative.dev/",
    "knative_dev:",
    "cloudonefs",
    "cloudvolumesgcp",
    "netapp.com/",
    "_netapp_com:",
    "netapp_com:",
)


def filter_app_metrics(all_metrics):
    """Keep only metrics likely to be app-specific or useful for incident investigation.

    Strategy: exclude known infrastructure prefixes and vendor substrings.
    Keep: container_* (cadvisor per-pod), kube_* (kube-state-metrics), http_*, grpc_*,
          and any service-specific custom metrics.
    """
    excluded = []
    kept = []

    for m in all_metrics:
        # Check substrings first
        if any(s in m for s in _INFRA_SUBSTRINGS):
            excluded.append(m)
            continue
        # Check prefixes
        if any(m.startswith(p) for p in _INFRA_PREFIXES):
            excluded.append(m)
            continue
        kept.append(m)

    return kept, excluded


def probe_metric(base, headers, metric, service, namespace):
    """Check if a metric has data for this service. Returns value or None."""
    selectors = [
        f'kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service}"',
        f'kubernetes_namespace="{namespace}",pod=~"{service}.*"',
    ]
    for sel in selectors:
        promql = f"{metric}{{{sel}}}"
        url = f"{base}/query?query={quote(promql)}"
        try:
            resp = requests.get(url, headers=headers, timeout=5)
            if resp.status_code == 200:
                results = resp.json().get("data", {}).get("result", [])
                if results:
                    return results[0].get("value", [None, "?"])[1]
        except Exception:
            pass
    return None


def probe_metrics_parallel(base, headers, metrics, service, namespace, max_workers=10):
    """Probe metrics in parallel. Returns list of {metric, value}."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    found = []
    total = len(metrics)
    done = 0

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(probe_metric, base, headers, m, service, namespace): m
            for m in metrics
        }
        for future in as_completed(futures):
            done += 1
            m = futures[future]
            val = future.result()
            if val is not None:
                print(f"    [{done}/{total}] HIT  {m} = {val}")
                found.append({"metric": m, "value": val})
            elif done % 50 == 0:
                print(f"    [{done}/{total}] ... probing")
    return found


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--service", required=True)
    parser.add_argument("--namespace", default="production")
    parser.add_argument("--project", default="")
    parser.add_argument("--dry-run", action="store_true", help="Only show filtered list, don't probe")
    args = parser.parse_args()

    project = args.project or (GCP_PROJECTS[0] if GCP_PROJECTS else "")
    if not project:
        print("ERROR: No GCP project. Set GCP_PROJECTS in .env")
        return

    token = _get_token()
    headers = {"Authorization": f"Bearer {token}"}
    base = _gmp_base(project)

    print(f"Service: {args.service} / {args.namespace} / {project}")
    print("=" * 60)

    # Step 1: Fetch all metric names
    print("\n[1] Fetching all metric names from GMP...")
    all_metrics = fetch_all_metric_names(base, headers)
    print(f"    Total in project: {len(all_metrics)}")

    if not all_metrics:
        print("    ERROR: Could not fetch metric names")
        return

    # Step 2: Filter out GCP platform metrics
    print("\n[2] Filtering out GCP platform metrics...")
    app_metrics, excluded = filter_app_metrics(all_metrics)
    print(f"    Excluded (GCP platform): {len(excluded)}")
    print(f"    Remaining (app/k8s):     {len(app_metrics)}")
    print(f"\n    App/K8s metrics:")
    for m in sorted(app_metrics):
        print(f"      - {m}")

    if args.dry_run:
        print("\n[--dry-run] Stopping here. Remove --dry-run to probe each metric.")
        out_dir = Path("artifacts/metric_discovery")
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{args.service}_filtered.json"
        output = {
            "service": args.service,
            "namespace": args.namespace,
            "project": project,
            "discovered_at": datetime.now(timezone.utc).isoformat(),
            "total_project_metrics": len(all_metrics),
            "filtered_app_metrics": sorted(app_metrics),
            "excluded_count": len(excluded),
        }
        out_file.write_text(json.dumps(output, indent=2))
        print(f"\nSaved filtered list to: {out_file}")
        return

    # Step 3: Probe each remaining metric against the service (parallel)
    print(f"\n[3] Probing {len(app_metrics)} metrics for {args.service} (10 parallel)...")
    print("-" * 60)

    found = probe_metrics_parallel(base, headers, sorted(app_metrics), args.service, args.namespace)

    # Summary
    print("\n" + "=" * 60)
    print(f"RESULT: {args.service} exposes {len(found)} metrics")
    print("=" * 60)
    for f in found:
        print(f"  + {f['metric']} = {f['value']}")

    # Save to file
    out_dir = Path("artifacts/metric_discovery")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{args.service}.json"
    output = {
        "service": args.service,
        "namespace": args.namespace,
        "project": project,
        "discovered_at": datetime.now(timezone.utc).isoformat(),
        "total_project_metrics": len(all_metrics),
        "filtered_app_metrics": len(app_metrics),
        "found_metrics": found,
        "not_found_metrics": [m for m in sorted(app_metrics) if m not in [f["metric"] for f in found]],
    }
    out_file.write_text(json.dumps(output, indent=2))
    print(f"\nSaved to: {out_file}")


if __name__ == "__main__":
    main()
