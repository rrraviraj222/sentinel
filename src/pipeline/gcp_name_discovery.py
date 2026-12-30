"""
GCP Name Discovery for Service Registry

Automatically discovers GCP service names from recent logs and populates
the registry's gcp[] column. This is Step 4.5 in setup_fresh.py.

Implements the discovery flow:
  1. Query GCP logs from last 24h
  2. Extract jsonPayload.type field (the logging service name)
  3. Match to K8s pod names to filter by namespace
  4. Call LLM to match GCP names to registry rows
  5. Populate gcp[] arrays and save registry

Non-blocking: runs in background, doesn't slow setup_fresh.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from pathlib import Path

_log = logging.getLogger("gcp_discovery")


def discover_gcp_names_from_logs(namespace: str, hours: int = 24) -> dict[str, list[str]]:
    """
    Query GCP logs to find all unique service names for a namespace.
    
    Returns: {service_name: count_of_logs}
    
    This queries recent logs and extracts jsonPayload.type values,
    which come from each service's logging formatter ApplicationType.
    """
    try:
        from google.cloud import logging_v2
        
        client = logging_v2.Client(project="my-gcp-project-prod")
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        
        # Query: all logs from namespace in last N hours
        query = f'resource.labels.namespace_name="{namespace}" AND timestamp>="{since}" AND jsonPayload.type != ""'
        
        _log.info(f"Querying GCP logs for {namespace} (last {hours}h)...")
        services = {}
        
        entries = list(client.list_entries(filter_=query, max_results=1000, page_size=100))
        
        for entry in entries:
            if entry.payload and isinstance(entry.payload, dict):
                service_name = entry.payload.get('type')
                if service_name:
                    services[service_name] = services.get(service_name, 0) + 1
        
        if services:
            _log.info(f"Found {len(services)} unique services logging to GCP: {list(services.keys())}")
        else:
            _log.warning(f"No services found logging to GCP for {namespace}")
        
        return services
        
    except Exception as e:
        _log.warning(f"GCP log query failed: {e}")
        return {}


def discover_gcp_names_by_pod_pattern(pod_pattern: str, namespace: str, hours: int = 24) -> dict[str, list[str]]:
    """
    Find GCP service names for pods matching a pattern.
    
    Returns: {service_name: [pod_names]}
    
    Useful for debugging a specific service like "order-service".
    """
    try:
        from google.cloud import logging_v2
        
        client = logging_v2.Client(project="my-gcp-project-prod")
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        
        query = f'''
        resource.labels.namespace_name="{namespace}"
        AND resource.labels.pod_name=~"{pod_pattern}.*"
        AND timestamp>="{since}"
        AND jsonPayload.type != ""
        '''
        
        _log.info(f"Querying GCP logs for pods matching: {pod_pattern}")
        services = {}
        
        entries = list(client.list_entries(filter_=query, max_results=100, page_size=50))
        
        for entry in entries:
            if entry.payload and isinstance(entry.payload, dict):
                service_name = entry.payload.get('type')
                pod_name = entry.resource.labels.get('pod_name') if entry.resource else 'N/A'
                
                if service_name:
                    if service_name not in services:
                        services[service_name] = []
                    services[service_name].append(pod_name)
        
        if services:
            _log.info(f"Found services for {pod_pattern}: {list(services.keys())}")
        else:
            _log.warning(f"No logs found for pods matching: {pod_pattern}")
        
        return services
        
    except Exception as e:
        _log.warning(f"GCP pod pattern query failed: {e}")
        return {}


def auto_discover_gcp_names(namespace: str, background: bool = False) -> dict[str, Any]:
    """
    Main discovery entry point. Called by setup_fresh.py Step 4.5.
    
    If background=True: starts thread and returns immediately (non-blocking)
    If background=False: runs sync and returns results
    
    Returns: {
        "started": bool,
        "services_found": int,
        "names_mapped": int,
        "reason": str (if started=False)
    }
    """
    if background:
        import threading
        t = threading.Thread(
            target=_discover_sync,
            args=(namespace,),
            daemon=True
        )
        t.start()
        return {
            "started": True,
            "services_found": 0,  # Estimate, real count happens in background
            "names_mapped": 0,
        }
    else:
        return _discover_sync(namespace)


def _discover_sync(namespace: str) -> dict[str, Any]:
    """
    Synchronous discovery implementation.
    Queries GCP, matches to registry, saves results.
    """
    from src.pipeline.service_registry import _all_rows, enrich_gcp_names, _load_infra_exclusions
    
    _log.info(f"=== Starting GCP Name Discovery for {namespace} ===")
    
    # Step 1: Query GCP logs for last 24h
    gcp_services = discover_gcp_names_from_logs(namespace, hours=24)
    
    if not gcp_services:
        _log.warning("No GCP services found — discovery skipped")
        return {
            "started": False,
            "services_found": 0,
            "names_mapped": 0,
            "reason": "No logs found in GCP for namespace"
        }
    
    # Step 2: Filter out infrastructure services
    exclusions = _load_infra_exclusions()
    filtered_gcp_names = [name for name in gcp_services.keys() if name not in exclusions]
    
    _log.info(f"GCP services found: {len(filtered_gcp_names)} (after filtering infra)")
    
    # Step 3: Load registry and check which names are already mapped
    registry_rows = _all_rows(namespace)
    if not registry_rows:
        _log.warning("No services in registry — discovery skipped")
        return {
            "started": False,
            "services_found": len(filtered_gcp_names),
            "names_mapped": 0,
            "reason": "Registry empty or not built yet"
        }
    
    # Step 4: Call LLM to match GCP names to registry
    mapped_count = enrich_gcp_names(filtered_gcp_names, namespace)
    
    _log.info(f"=== GCP Discovery Complete: {mapped_count} names mapped ===")
    
    return {
        "started": True,
        "services_found": len(filtered_gcp_names),
        "names_mapped": mapped_count,
        "reason": "Success"
    }


def validate_discovered_names(namespace: str) -> dict[str, Any]:
    """
    Validate that discovered GCP names actually exist in recent logs.
    Returns validation report for each service.
    
    Usage: After discovery completes, run this to verify names are correct.
    """
    from src.pipeline.service_registry import _all_rows
    
    try:
        from google.cloud import logging_v2
        
        _log.info(f"Validating GCP names for {namespace}...")
        
        client = logging_v2.Client(project="my-gcp-project-prod")
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        
        registry_rows = _all_rows(namespace)
        validation_report = {}
        
        for canonical, row in registry_rows.items():
            gcp_names = row.get("gcp", [])
            validation_report[canonical] = {
                "gcp_names": gcp_names,
                "validation_results": {}
            }
            
            for gcp_name in gcp_names:
                query = f'''
                resource.labels.namespace_name="{namespace}"
                AND jsonPayload.type="{gcp_name}"
                AND timestamp>="{since}"
                '''
                
                try:
                    entries = list(client.list_entries(filter_=query, max_results=1, page_size=1))
                    has_logs = len(entries) > 0
                    validation_report[canonical]["validation_results"][gcp_name] = {
                        "has_logs": has_logs,
                        "status": "VERIFIED" if has_logs else "NO_LOGS"
                    }
                except Exception as e:
                    validation_report[canonical]["validation_results"][gcp_name] = {
                        "has_logs": False,
                        "status": f"ERROR: {e}"
                    }
        
        # Print report
        for canonical, data in validation_report.items():
            for gcp_name, result in data["validation_results"].items():
                status = result["status"]
        
        return validation_report
        
    except Exception as e:
        _log.error(f"Validation failed: {e}")
        return {}
