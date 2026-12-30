"""
Metrics Provider
=================
Abstraction for metrics access. Routes to GCP GMP (default) or local Prometheus.
Never crashes — returns degraded result if all sources fail.

Usage:
    from src.integrations.metrics_provider import MetricsProvider
    provider = MetricsProvider(service="inventory-api", namespace="production")
    result = provider.get_health_summary(time_range="30m")
"""

import os
from datetime import datetime, timedelta, timezone

from src.common.logger import get_logger
from src.core.config import GCP_PROJECTS

logger = get_logger()

# Set to "true" to prefer local Prometheus over GMP
USE_LOCAL_PROMETHEUS = os.getenv("USE_LOCAL_PROMETHEUS", "false").lower() == "true"


class MetricsProvider:
    """Unified metrics access. GMP by default, Prometheus as opt-in."""

    def __init__(self, service: str, namespace: str = "", project_id: str = ""):
        self.service = service
        self.namespace = namespace
        self.project_id = project_id or (GCP_PROJECTS[0] if GCP_PROJECTS else "")
        self.source = "degraded"

    def get_health_summary(self, time_range: str = "30m") -> dict:
        """Get CPU + memory metrics. Returns {data, source, error}."""
        if USE_LOCAL_PROMETHEUS:
            result = self._try_local_prometheus(time_range)
            if result["source"] == "local_prometheus":
                return result
            logger.info("[GMP FALLBACK] Prometheus unavailable, switching to GMP")

        result = self._try_gmp(time_range)
        if result["source"] == "gcp_gmp":
            return result

        # Last resort: try local Prometheus if GMP also failed and we haven't tried yet
        if not USE_LOCAL_PROMETHEUS:
            result = self._try_local_prometheus(time_range)
            if result["source"] == "local_prometheus":
                return result

        return {"data": "Metrics unavailable from all sources", "source": "degraded", "error": result.get("error", "")}

    def get_cpu(self, time_range: str = "30m") -> dict:
        """Get CPU metrics only."""
        return self._query_gmp("cpu", time_range)

    def get_memory(self, time_range: str = "30m") -> dict:
        """Get memory metrics only."""
        return self._query_gmp("memory", time_range)

    def get_restarts(self, time_range: str = "30m") -> dict:
        """Get restart count."""
        return self._query_gmp("restarts", time_range)

    def get_historical_metrics(self, start_time: str, end_time: str, step: str = "5m") -> dict:
        """Get historical metrics for a specific time window using all profile queries."""
        try:
            from src.integrations.gcp.gmp_metrics import _load_profile_queries, _FALLBACK_QUERIES
            from src.core.rate_limiter import query_gmp_safe

            queries = _load_profile_queries(self.service, self.namespace)
            for key, tmpl in _FALLBACK_QUERIES.items():
                if key not in queries:
                    queries[key] = tmpl.format(namespace=self.namespace, service=self.service)

            parts = []
            for metric_type, promql in queries.items():
                try:
                    result = query_gmp_safe(self.project_id, promql, start_time, end_time, step)
                    series = result.get("data", {}).get("result", [])
                    count = sum(len(s.get("values", [])) for s in series)
                    parts.append(f"[GMP Historical] {metric_type}: {count} datapoints")
                except Exception as e:
                    parts.append(f"[GMP Historical] {metric_type}: unavailable ({e})")

            self.source = "gcp_gmp"
            return {"data": "\n".join(parts), "source": "gcp_gmp"}

        except Exception as e:
            logger.warning(f"Historical GMP query failed: {e}")
            return {"data": f"Historical metrics unavailable: {e}", "source": "degraded", "error": str(e)}

    def get_structured_metrics(self, start_time: str = "", end_time: str = "", step: str = "5m") -> dict:
        """Return structured timeseries datapoints for UI charts.
        Reads ALL validated queries from the registry profile dynamically.
        """
        try:
            from src.integrations.gcp.gmp_metrics import _scale_value, _unit_label, _load_profile_queries, _FALLBACK_QUERIES
            from src.core.rate_limiter import query_gmp_safe, query_gmp_batched

            now = datetime.now(timezone.utc)
            end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00")) if end_time else now
            start_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00")) if start_time else now - timedelta(hours=1)
            start_iso = start_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

            # All queries from profile; add fallback core metrics if absent
            queries = _load_profile_queries(self.service, self.namespace)
            for key, tmpl in _FALLBACK_QUERIES.items():
                if key not in queries:
                    queries[key] = tmpl.format(namespace=self.namespace, service=self.service)

            total_minutes = int((end_dt - start_dt).total_seconds() / 60)
            structured: dict = {"source": "degraded"}

            for metric_type, promql in queries.items():
                try:
                    if total_minutes > 60:
                        result = query_gmp_batched(self.project_id, promql, start_iso, end_iso, step)
                    else:
                        result = query_gmp_safe(self.project_id, promql, start_iso, end_iso, step)
                    series = result.get("data", {}).get("result", [])
                    datapoints = [
                        {
                            "timestamp": datetime.fromtimestamp(int(v[0]), tz=timezone.utc).isoformat(),
                            "value": _scale_value(float(v[1]), metric_type, promql),
                            "unit": _unit_label(metric_type),
                        }
                        for s in series
                        for v in s.get("values", [])
                    ]
                    structured[metric_type] = datapoints
                except Exception as e:
                    logger.warning(f"[MetricsProvider] {metric_type} query failed for window {start_iso} to {end_iso}: {e}")
                    structured[metric_type] = []

            if any(v for k, v in structured.items() if k != "source"):
                structured["source"] = "gcp_gmp"

            logger.info(
                f"[MetricsProvider] structured metrics for {self.service}: "
                + " ".join(f"{k}={len(v)}" for k, v in structured.items() if isinstance(v, list))
            )
            return structured

        except Exception as e:
            logger.warning(f"Structured metrics query failed: {e}")
            return {"source": "degraded", "error": str(e)}

    # ──────────────────────────────────────────────────────────
    # Internal methods
    # ──────────────────────────────────────────────────────────

    def _try_gmp(self, time_range: str) -> dict:
        """Query GCP GMP using all validated profile queries."""
        try:
            from src.integrations.gcp.gmp_metrics import query_gmp_metrics_range, _load_profile_queries, _FALLBACK_QUERIES

            queries = _load_profile_queries(self.service, self.namespace)
            for key, tmpl in _FALLBACK_QUERIES.items():
                if key not in queries:
                    queries[key] = tmpl.format(namespace=self.namespace, service=self.service)

            parts = []
            any_success = False
            for metric_type in queries:
                result = query_gmp_metrics_range.invoke({
                    "service_name": self.service,
                    "namespace": self.namespace,
                    "metric_type": metric_type,
                    "project_id": self.project_id,
                })
                if "❌" not in str(result):
                    any_success = True
                parts.append(f"[GMP] {metric_type}:\n{result}")

            if not any_success:
                return {"data": "\n".join(parts), "source": "degraded", "error": "GMP returned errors for all metrics"}

            self.source = "gcp_gmp"
            logger.info(f"Metrics from GCP GMP for {self.service}/{self.namespace}")
            return {"data": "\n\n".join(parts), "source": "gcp_gmp"}

        except Exception as e:
            logger.warning(f"GMP query failed: {e}")
            return {"data": "", "source": "degraded", "error": str(e)}

    def _try_local_prometheus(self, time_range: str) -> dict:
        """Query local Prometheus (localhost:9090)."""
        try:
            from src.tools.gcp.matrics import get_service_health_summary

            result = get_service_health_summary.invoke({
                "project_id": self.project_id,
                "service_name": self.service,
                "namespace": self.namespace,
                "time_range": time_range,
            })

            result_str = str(result)
            if "connection refused" in result_str.lower() or "max retries" in result_str.lower():
                return {"data": "", "source": "degraded", "error": "Prometheus connection refused"}

            self.source = "local_prometheus"
            logger.info(f"Metrics from local Prometheus for {self.service}")
            return {"data": result, "source": "local_prometheus"}

        except Exception as e:
            return {"data": "", "source": "degraded", "error": str(e)}

    def _query_gmp(self, metric_type: str, time_range: str) -> dict:
        """Query a single metric type from GMP."""
        try:
            from src.integrations.gcp.gmp_metrics import query_gmp_metrics_range

            result = query_gmp_metrics_range.invoke({
                "service_name": self.service,
                "namespace": self.namespace,
                "metric_type": metric_type,
                "project_id": self.project_id,
            })

            return {"data": result, "source": "gcp_gmp"}

        except Exception as e:
            return {"data": f"{metric_type} unavailable: {e}", "source": "degraded", "error": str(e)}
