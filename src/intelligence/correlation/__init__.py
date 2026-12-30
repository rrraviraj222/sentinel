"""
Correlation Intelligence Package
==================================
Cross-incident correlation and alert clustering.

Public API:
    correlate(service, root_service, signals, ...)  -> dict
    cluster_alerts(alerts, time_window_minutes)     -> list[dict]
"""
from src.intelligence.correlation.incident_correlator import correlate
from src.intelligence.correlation.alert_clusterer import cluster_alerts

__all__ = ["correlate", "cluster_alerts"]
