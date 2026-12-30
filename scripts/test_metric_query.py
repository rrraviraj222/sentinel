"""Query discovered metrics for a service to verify we get real time-series data.

Reads from artifacts/metric_discovery/{service}.json (output of test_metric_discovery.py)
and queries each metric over a time range via GMP query_range API.

Run (PowerShell):
    $env:PYTHONPATH="."; $env:PYTHONIOENCODING="utf-8"; venv\Scripts\python scripts\test_metric_query.py --service order-service --namespace production
"""

import argparse
import json
import subprocess
from datetime import datetime, timezone, timedelta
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


def query_metric_range(base, headers, metric, service, namespace, start, end, step="60s"):
    """Query a metric over a time range. Returns list of series or None."""
    selectors = [
        f'kubernetes_namespace="{namespace}",app_kubernetes_io_name="{service}"',
        f'kubernetes_namespace="{namespace}",pod=~"{service}.*"',
    ]
    for sel in selectors:
        promql = f"{metric}{{{sel}}}"
        params = f"query={quote(promql)}&start={start}&end={end}&step={step}"
        url = f"{base}/query_range?{params}"
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if resp.status_code == 200:
                results = resp.json().get("data", {}).get("result", [])
                if results:
                    return results
        except Exception:
            pass
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--service", required=True)
    parser.add_argument("--namespace", default="production")
    parser.add_argument("--hours", type=int, default=1, help="Look-back window in hours")
    parser.add_argument("--project", default="")
    parser.add_argument("--step", default="60s", help="Query step interval")
    args = parser.parse_args()

    project = args.project or (GCP_PROJECTS[0] if GCP_PROJECTS else "")
    if not project:
        print("ERROR: No GCP project. Set GCP_PROJECTS in .env")
        return

    # Load discovered metrics
    discovery_file = Path(f"artifacts/metric_discovery/{args.service}.json")
    if not discovery_file.exists():
        print(f"ERROR: No discovery file at {discovery_file}")
        print(f"Run first: python scripts/test_metric_discovery.py --service {args.service} --namespace {args.namespace}")
        return

    data = json.loads(discovery_file.read_text())
    metrics = [m["metric"] for m in data.get("found_metrics", [])]
    if not metrics:
        print(f"ERROR: No metrics found in {discovery_file}")
        return

    token = _get_token()
    headers = {"Authorization": f"Bearer {token}"}
    base = _gmp_base(project)

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=args.hours)
    start_ts = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_ts = end.strftime("%Y-%m-%dT%H:%M:%SZ")

    print(f"Service: {args.service} / {args.namespace}")
    print(f"Window:  {start_ts} -> {end_ts} ({args.hours}h)")
    print(f"Metrics: {len(metrics)} discovered")
    print("=" * 70)

    got_data = []
    no_data = []

    for i, metric in enumerate(metrics):
        results = query_metric_range(base, headers, metric, args.service, args.namespace, start_ts, end_ts, args.step)
        if results:
            # Count data points
            total_points = sum(len(r.get("values", [])) for r in results)
            series_count = len(results)
            # Get latest value
            latest = results[0].get("values", [])[-1][1] if results[0].get("values") else "?"
            print(f"  [{i+1:3}/{len(metrics)}] DATA  {metric}")
            print(f"           series={series_count}  points={total_points}  latest={latest}")
            got_data.append({
                "metric": metric,
                "series_count": series_count,
                "data_points": total_points,
                "latest_value": latest,
            })
        else:
            print(f"  [{i+1:3}/{len(metrics)}] EMPTY {metric}")
            no_data.append(metric)

    # Summary
    print("\n" + "=" * 70)
    print(f"SUMMARY: {len(got_data)} with data / {len(no_data)} empty / {len(metrics)} total")
    print("=" * 70)

    if got_data:
        print(f"\n  METRICS WITH DATA ({len(got_data)}):")
        for m in got_data:
            print(f"    + {m['metric']}  (series={m['series_count']}, points={m['data_points']})")

    if no_data:
        print(f"\n  METRICS WITH NO DATA ({len(no_data)}):")
        for m in no_data:
            print(f"    - {m}")

    # Save results
    out_dir = Path("artifacts/metric_discovery")
    out_file = out_dir / f"{args.service}_query_results.json"
    output = {
        "service": args.service,
        "namespace": args.namespace,
        "project": project,
        "queried_at": datetime.now(timezone.utc).isoformat(),
        "window_hours": args.hours,
        "step": args.step,
        "start": start_ts,
        "end": end_ts,
        "metrics_with_data": got_data,
        "metrics_without_data": no_data,
    }
    out_file.write_text(json.dumps(output, indent=2))
    print(f"\nSaved to: {out_file}")


if __name__ == "__main__":
    main()
