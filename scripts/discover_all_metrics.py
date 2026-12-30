"""Discover metrics for all services in the registry.

Probes all candidate metrics per service in parallel against live GMP and
produces service_metrics_map.json (service -> metric list).  This file is
the input to metric_discovery.py which classifies and validates each metric
into a per-service observability profile.

Run (PowerShell):
    $env:PYTHONPATH="."; $env:PYTHONIOENCODING="utf-8"; venv\\Scripts\\python scripts\\discover_all_metrics.py

Options:
    --namespace production   default
    --max-services 0      limit total services (0 = all)
    --service <name>      target a single service (merges into existing map)
    --project <id>        override GCP project
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

from src.core.config import GCP_PROJECTS, GCLOUD_PATH

logger = logging.getLogger(__name__)

# ── GMP helpers ───────────────────────────────────────────────────────────────

_TOKEN_LOCK = threading.Lock()
_token_cache: dict[str, str | float] = {"value": "", "expires_at": 0.0}
_TOKEN_TTL = 55 * 60  # refresh 5 min before 60-min expiry


def _get_token() -> str:
    """Return a cached Bearer token, refreshing when near expiry."""
    with _TOKEN_LOCK:
        if time.time() < float(_token_cache["expires_at"]):
            return str(_token_cache["value"])
        token = subprocess.check_output(
            [GCLOUD_PATH, "auth", "print-access-token"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if not token:
            raise RuntimeError("gcloud returned empty access token")
        _token_cache["value"] = token
        _token_cache["expires_at"] = time.time() + _TOKEN_TTL
        return token


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_get_token()}"}


def _base(project: str) -> str:
    return f"https://monitoring.googleapis.com/v1/projects/{project}/location/global/prometheus/api/v1"


def _gmp_get(url: str, params: dict | None = None, retries: int = 3, timeout: int = 10) -> dict:
    """GET with exponential backoff retry on transient errors (429, 5xx, network)."""
    delay = 1.0
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            r = requests.get(url, params=params, headers=_headers(), timeout=timeout)
            if r.status_code == 429 or r.status_code >= 500:
                logger.debug("GMP %s attempt %d: status %d, retrying", url, attempt, r.status_code)
                time.sleep(delay)
                delay *= 2
                continue
            return r.json() if r.status_code == 200 else {}
        except requests.RequestException as exc:
            last_exc = exc
            logger.debug("GMP request failed attempt %d: %s", attempt, exc)
            time.sleep(delay)
            delay *= 2
    logger.warning("GMP request failed after %d retries: %s", retries, last_exc)
    return {}


# ── Metric name filter ────────────────────────────────────────────────────────

_INFRA_PREFIXES = (
    "node_", "machine_", "prometheus_", "promhttp_", "otelcol_", "redis_",
    "metrics_executor_", "spark_", "rest_client_", "workqueue_",
    "leader_election_", "controller_runtime_", "scrape_", "net_conntrack_",
    "volume_manager_", "opencost_", "go_gc_", "go_godebug_", "go_memstats_",
    "go_sched_", "go_memory_", "go_cpu_", "go_threads", "go_goroutines",
    "go_info", "cluster_autoscaler_", "jaeger_", "coredns_", "python_",
    "nodejs_", "jvm_", "process_runtime_dotnet_", "process_",
    "kube_node_", "kube_job_", "kube_cronjob_", "kube_daemonset_",
    "kube_statefulset_", "kube_deployment_", "kube_horizontalpodautoscaler_",
    "kube_namespace_", "kube_resourcequota_", "kube_service_",
    "kube_configmap_", "kube_secret_", "kube_endpoint_",
    "ec_System_", "ec_Microsoft_", "etcd_", "apiserver_", "kubelet_",
    "scheduler_", "target_info", "service_selector_labels",
    "statefulSet_match_labels", "awscni_", "awslbc_", "certmanager_",
    "certwatcher_", "fluentd_", "kube2iam_", "kubecost_", "dotnet_",
    "googlecloudmonitoring_", "go_cgo_", "go_sync_",
)
_INFRA_SUBS = (
    "googleapis.com/", "_googleapis_com:", "googleapis_com:",
    "kubernetes.io/", "kubernetes_io:", "istio.io/", "istio_io:",
    "knative.dev/", "knative_dev:", "cloudonefs", "cloudvolumesgcp",
    "netapp.com/", "_netapp_com:", "netapp_com:",
)


def _filter(all_metrics: list[str]) -> list[str]:
    return [
        m for m in all_metrics
        if not any(s in m for s in _INFRA_SUBS)
        and not any(m.startswith(p) for p in _INFRA_PREFIXES)
    ]


# ── Discovery via batched instant queries ─────────────────────────────────────

def _probe_batch(base: str, batch: list[str], service: str, namespace: str) -> set[str]:
    """Query up to 10 metrics at once using `or`. Returns metric names with data."""
    found: set[str] = set()
    for sel in [
        f'app_kubernetes_io_name="{service}",kubernetes_namespace="{namespace}"',
        f'pod=~"{service}.*",kubernetes_namespace="{namespace}"',
    ]:
        expr = " or ".join(f"{m}{{{sel}}}" for m in batch)
        data = _gmp_get(f"{base}/query", params={"query": expr})
        for result in data.get("data", {}).get("result", []):
            name = result.get("metric", {}).get("__name__", "")
            if name:
                found.add(name)
        if found:
            break
    return found


def _discover(base: str, service: str, namespace: str, candidates: list[str]) -> list[str]:
    """Probe candidates in batches of 10 using parallel workers."""
    batches = [candidates[i:i + 10] for i in range(0, len(candidates), 10)]
    found: set[str] = set()
    with ThreadPoolExecutor(max_workers=10) as pool:
        for result in pool.map(lambda b: _probe_batch(base, b, service, namespace), batches):
            found.update(result)
    return sorted(m for m in found if _filter([m]))



# ── Atomic file write ─────────────────────────────────────────────────────────

def _write_json(path: Path, data: dict) -> None:
    """Write JSON atomically via a temp file to avoid partial writes on crash."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def _merge_map(path: Path, new_data: dict) -> dict:
    """
    Merge new_data into the existing map file.
    - Top-level metadata fields (namespace, project, discovered_at, etc.) are overwritten.
    - services dict is merged at the service level: existing services are preserved,
      new/updated services are inserted or replaced.
    Returns the merged dict ready for writing.
    """
    merged: dict = {}
    if path.exists():
        try:
            merged = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not read existing map %s — will overwrite: %s", path, exc)
            merged = {}
    existing_services = merged.get("services", {})
    existing_services.update(new_data.get("services", {}))
    merged.update(new_data)
    merged["services"] = existing_services
    merged["total_services"] = len(existing_services)
    return merged


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    parser = argparse.ArgumentParser()
    parser.add_argument("--namespace", default="production")
    parser.add_argument("--project", default="")
    parser.add_argument("--max-services", type=int, default=0)
    parser.add_argument("--service", default="", help="Target a single service by name")
    args = parser.parse_args()

    project = args.project or (GCP_PROJECTS[0] if GCP_PROJECTS else "")
    if not project:
        print("ERROR: No GCP project configured")
        return

    reg_path = Path("data/service_registry.json")
    if not reg_path.exists():
        print(f"ERROR: {reg_path} not found — run setup_fresh.py first")
        return
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    services = list(reg.get(args.namespace, {}).get("services", {}).keys())
    if not services:
        print(f"ERROR: No services found for namespace '{args.namespace}'")
        return
    if args.service:
        services = [s for s in services if s == args.service]
        if not services:
            print(f"ERROR: Service '{args.service}' not found in namespace '{args.namespace}'")
            return
    if args.max_services > 0:
        services = services[:args.max_services]

    base = _base(project)
    out_dir = Path("artifacts/metric_discovery")
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Project: {project} | Namespace: {args.namespace} | Services: {len(services)}")
    print("=" * 70)

    # ── Step 1: fetch + filter candidate metric names ─────────────────────
    print("\n[1] Fetching metric names from GMP...")
    all_metrics_data = _gmp_get(f"{base}/label/__name__/values", timeout=30)
    all_metrics = all_metrics_data.get("data", [])
    if not all_metrics:
        print("ERROR: Failed to fetch metric names from GMP — check credentials and project")
        return
    candidates = _filter(all_metrics)
    print(f"    {len(all_metrics)} total → {len(candidates)} candidates after filter")

    # ── Step 2: discover metrics for all services in parallel ─────────────
    print(f"\n[2] Discovering metrics for {len(services)} services (5 parallel)...")
    lock = threading.Lock()
    service_metrics: dict[str, list[str]] = {}
    namespace = args.namespace  # capture for closure — avoid args reference in thread

    def _process(svc: str) -> tuple[str, list[str]]:
        found = _discover(base, svc, namespace, candidates)
        with lock:
            print(f"    ✓ {svc:<45} {len(found):>3} metrics  [DONE]")
        return svc, found

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=5) as pool:
        for svc, found in pool.map(_process, services):
            service_metrics[svc] = found
    print(f"\n    Done in {time.time() - t0:.1f}s")

    map_file = out_dir / "service_metrics_map.json"
    _write_json(map_file, _merge_map(map_file, {
        "namespace": namespace,
        "project": project,
        "discovered_at": datetime.now(timezone.utc).isoformat(),
        "candidates_probed": len(candidates),
        "services": service_metrics,
    }))
    merged_total = len(json.loads(map_file.read_text(encoding="utf-8")).get("services", {}))
    print(f"\n    Saved: {map_file} ({len(service_metrics)} updated, {merged_total} total services)")

    # ── Final summary ─────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("SUMMARY — metrics per service")
    print("=" * 70)
    for svc in sorted(service_metrics, key=lambda s: len(service_metrics[s]), reverse=True):
        print(f"  {svc:<45} {len(service_metrics[svc]):>3} metrics")
    print(f"\nOutput: {map_file}  ({merged_total} total services in map)")


if __name__ == "__main__":
    main()
