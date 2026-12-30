"""
Routing Evaluation Harness
============================
Tests chat_intent_router and set_direct_mode classification
without running the full 30-node RCA pipeline.

Usage:
    python scripts/evaluate_routing.py

Requires:
    - AWS Bedrock credentials (gimme-aws-creds --profile bedrock)
    - tests/evaluation_queries.json
"""

import sys
import json
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.graph.routers.chat_intent_router import chat_intent_router
from src.graph.nodes.set_direct_mode import _classify_domain


def load_test_cases() -> list[dict]:
    path = Path(__file__).parent.parent / "tests" / "evaluation_queries.json"
    with open(path) as f:
        return json.load(f)


def evaluate_route(query: str) -> tuple[str, str | None]:
    """Run only intent classification + domain detection. No pipeline."""
    state = {"raw_input": query}
    route = chat_intent_router(state)

    domain = None
    if route.startswith("direct_"):
        domain = _classify_domain(query)

    return route, domain


def run_evaluation():
    cases = load_test_cases()
    print("=" * 80)
    print("ROUTING EVALUATION HARNESS")
    print("=" * 80)
    print(f"Test cases: {len(cases)}")
    print("-" * 80)

    results = []
    total_time = 0.0

    for i, case in enumerate(cases, 1):
        query = case["query"]
        expected_route = case["expected_route"]
        expected_domain = case.get("expected_domain")

        start = time.time()
        actual_route, actual_domain = evaluate_route(query)
        elapsed = time.time() - start
        total_time += elapsed

        route_pass = actual_route == expected_route
        domain_pass = True
        if expected_domain:
            domain_pass = actual_domain == expected_domain

        overall_pass = route_pass and domain_pass
        status = "PASS" if overall_pass else "FAIL"

        results.append({
            "query": query,
            "expected_route": expected_route,
            "actual_route": actual_route,
            "expected_domain": expected_domain,
            "actual_domain": actual_domain,
            "route_pass": route_pass,
            "domain_pass": domain_pass,
            "overall_pass": overall_pass,
            "time_ms": round(elapsed * 1000),
        })

        # Print result
        route_indicator = "✅" if route_pass else "❌"
        domain_indicator = ""
        if expected_domain:
            domain_indicator = f" | domain: {'✅' if domain_pass else '❌'} {actual_domain}"

        print(
            f"[{status:4s}] {i:2d}. {query[:55]:55s} "
            f"| route: {route_indicator} {actual_route:18s}{domain_indicator} "
            f"| {elapsed*1000:.0f}ms"
        )

        if not overall_pass:
            if not route_pass:
                print(f"       ↳ expected route: {expected_route}, got: {actual_route}")
            if not domain_pass:
                print(f"       ↳ expected domain: {expected_domain}, got: {actual_domain}")

    # Summary
    print("-" * 80)
    passed = sum(1 for r in results if r["overall_pass"])
    failed = len(results) - passed
    accuracy = (passed / len(results)) * 100 if results else 0

    route_passed = sum(1 for r in results if r["route_pass"])
    domain_cases = [r for r in results if r["expected_domain"]]
    domain_passed = sum(1 for r in domain_cases if r["domain_pass"])

    print(f"\nRESULTS:")
    print(f"  Overall:  {passed}/{len(results)} ({accuracy:.1f}%)")
    print(f"  Route:    {route_passed}/{len(results)}")
    print(f"  Domain:   {domain_passed}/{len(domain_cases)}")
    print(f"  Time:     {total_time:.1f}s total, {total_time/len(results)*1000:.0f}ms avg")
    print()

    if failed > 0:
        print(f"FAILURES ({failed}):")
        for r in results:
            if not r["overall_pass"]:
                print(f"  - {r['query'][:60]}")
                print(f"    expected: route={r['expected_route']} domain={r['expected_domain']}")
                print(f"    actual:   route={r['actual_route']} domain={r['actual_domain']}")
        print()

    # Exit code
    if accuracy >= 80:
        print(f"{'✅' if accuracy >= 90 else '⚠️'} Accuracy: {accuracy:.1f}%")
        return 0
    else:
        print(f"❌ Accuracy below threshold: {accuracy:.1f}% (need ≥80%)")
        return 1


if __name__ == "__main__":
    sys.exit(run_evaluation())
