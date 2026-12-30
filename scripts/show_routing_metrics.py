"""
Show Routing Metrics
=====================
Displays routing observability metrics from JSONL.

Usage:
    python scripts/show_routing_metrics.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.observability.routing_metrics import summarize_routing_metrics, METRICS_PATH


def main():
    print("=" * 70)
    print("ROUTING OBSERVABILITY METRICS")
    print("=" * 70)
    print(f"Source: {METRICS_PATH}")
    print()

    summary = summarize_routing_metrics()

    if summary.get("total", 0) == 0:
        print("No metrics recorded yet. Run some queries first.")
        return

    print(f"Total queries:     {summary['total']}")
    print(f"Avg latency:       {summary['avg_latency_ms']}ms")
    print(f"Min/Max latency:   {summary['min_latency_ms']}ms / {summary['max_latency_ms']}ms")
    print(f"Fallback count:    {summary['fallback_count']}")
    print(f"Escalation count:  {summary['escalation_count']}")
    print()

    print("Route Distribution:")
    print("-" * 40)
    for route, count in summary["route_distribution"].items():
        pct = (count / summary["total"]) * 100
        bar = "#" * int(pct / 3)
        print(f"  {route:20s} {count:4d} ({pct:5.1f}%) {bar}")
    print()

    if summary["domain_distribution"]:
        print("Domain Distribution:")
        print("-" * 40)
        for domain, count in summary["domain_distribution"].items():
            print(f"  {domain:20s} {count:4d}")
        print()

    print("Last 10 Routes:")
    print("-" * 70)
    for r in summary["last_10"]:
        ts = r.get("timestamp", "")[:19]
        route = r.get("route_selected", "?")
        domain = r.get("target_domain", "")
        latency = r.get("latency_ms", "?")
        query = r.get("query", "")[:40]
        esc = " ⚠️ESC" if r.get("escalated_to_investigate") else ""
        fb = " ↩️FB" if r.get("fallback_used") else ""
        print(f"  {ts} | {route:18s} | {domain or '-':10s} | {latency:>5}ms | {query}{esc}{fb}")

    print()


if __name__ == "__main__":
    main()
