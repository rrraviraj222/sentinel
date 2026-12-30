#!/usr/bin/env python3
"""
Validate that service names in registry actually exist in GCP logs.
Tests each GCP name to see if logs are being received.
"""

import json
import sys
from datetime import datetime, timedelta
from google.cloud import logging_v2
from typing import Dict, List, Tuple

def validate_gcp_names(registry_path: str, project_id: str, lookback_hours: int = 24) -> Dict:
    """
    Query GCP logs for each service name in registry.
    Returns: {service: {gcp_name: {found: bool, log_count: int, latest_timestamp: str}}}
    """
    
    # Load registry
    with open(registry_path) as f:
        registry = json.load(f)
    
    client = logging_v2.Client(project=project_id)
    
    results = {}
    
    # Iterate through all namespaces and services
    for namespace_name, namespace_data in registry.items():
        if 'services' not in namespace_data:
            continue
        
        print(f"\n{'='*60}")
        print(f"Namespace: {namespace_name}")
        print('='*60)
        
        for service_name, service_data in namespace_data['services'].items():
            gcp_names = service_data.get('gcp', [])
            
            if not gcp_names:
                print(f"  [!] {service_name}: NO GCP NAMES CONFIGURED")
                continue
            
            results[service_name] = {}
            
            for gcp_name in gcp_names:
                # Query for this service name in jsonPayload.type
                filter_str = (
                    f'jsonPayload.type="{gcp_name}" '
                    f'AND timestamp>="{(datetime.utcnow() - timedelta(hours=lookback_hours)).isoformat()}Z"'
                )
                
                print(f"\n  Testing: {gcp_name}")
                print(f"    Query: {filter_str}")
                
                try:
                    entries = list(client.list_entries(
                        filter_=filter_str,
                        max_results=100,
                        page_size=10
                    ))
                    
                    if entries:
                        latest = entries[0].timestamp if entries else None
                        results[service_name][gcp_name] = {
                            'found': True,
                            'log_count': len(entries),
                            'latest_timestamp': str(latest),
                            'status': '[OK] FOUND'
                        }
                        print(f"    [OK] FOUND {len(entries)} logs (latest: {latest})")
                    else:
                        results[service_name][gcp_name] = {
                            'found': False,
                            'log_count': 0,
                            'latest_timestamp': None,
                            'status': '[X] NOT FOUND'
                        }
                        print(f"    [X] NO LOGS FOUND")
                
                except Exception as e:
                    results[service_name][gcp_name] = {
                        'found': False,
                        'error': str(e),
                        'status': f'[!] ERROR: {str(e)}'
                    }
                    print(f"    [!] ERROR: {str(e)}")
    
    return results

def validate_with_pod_name_pattern(project_id: str, namespace: str = "production", lookback_hours: int = 24) -> Dict:
    """
    Alternative: Query by pod_name pattern to see what's actually logging.
    Useful to discover actual logging names.
    """
    
    client = logging_v2.Client(project=project_id)
    
    print(f"\n{'='*60}")
    print(f"DISCOVERY: Querying ALL pods in {namespace} for actual logging types")
    print('='*60)
    
    # Query all logs and extract unique jsonPayload.type values
    filter_str = (
        f'resource.type="k8s_container" '
        f'AND resource.labels.namespace_name="{namespace}" '
        f'AND jsonPayload.type!="" '
        f'AND timestamp>="{(datetime.utcnow() - timedelta(hours=lookback_hours)).isoformat()}Z"'
    )
    
    print(f"\nDiscovery query:\n  {filter_str}\n")
    
    unique_types = {}
    
    try:
        entries = client.list_entries(filter_=filter_str, max_results=1000, page_size=100)
        
        count = 0
        for entry in entries:
            if entry.payload and isinstance(entry.payload, dict):
                log_type = entry.payload.get('type')
                if log_type:
                    if log_type not in unique_types:
                        unique_types[log_type] = {
                            'count': 0,
                            'latest': str(entry.timestamp),
                            'pod': entry.resource.labels.get('pod_name', 'unknown') if entry.resource else 'unknown'
                        }
                    unique_types[log_type]['count'] += 1
                    unique_types[log_type]['latest'] = str(entry.timestamp)
                    count += 1
        
        print(f"Found {count} logs with {len(unique_types)} unique jsonPayload.type values:\n")
        
        for log_type in sorted(unique_types.keys()):
            info = unique_types[log_type]
            print(f"  * {log_type}")
            print(f"    Count: {info['count']}, Latest: {info['latest']}, Pod: {info['pod']}")
        
        return unique_types
    
    except Exception as e:
        print(f"[X] Discovery query failed: {e}")
        return {}

def generate_registry_recommendations(discovered_types: Dict, existing_registry: Dict) -> None:
    """
    Compare discovered types against registry to recommend changes.
    """
    
    print(f"\n{'='*60}")
    print("RECOMMENDATIONS")
    print('='*60)
    
    discovered_set = set(discovered_types.keys())
    
    # Extract all configured GCP names from registry
    configured = set()
    for ns_data in existing_registry.values():
        if 'services' in ns_data:
            for service_data in ns_data['services'].values():
                configured.update(service_data.get('gcp', []))
    
    missing_in_registry = discovered_set - configured
    
    if missing_in_registry:
        print(f"\n[!] These types are logging but NOT in registry:")
        for t in sorted(missing_in_registry):
            info = discovered_types[t]
            print(f"    * {t} (count: {info['count']})")
    
    unused_in_registry = configured - discovered_set
    if unused_in_registry:
        print(f"\n[!] These registry entries are NOT found in recent logs:")
        for t in sorted(unused_in_registry):
            print(f"    * {t}")

if __name__ == "__main__":
    import os
    
    project_id = os.getenv('GCP_PROJECT', 'your-project-id')
    registry_path = 'data/service_registry.json'
    
    if len(sys.argv) > 1:
        project_id = sys.argv[1]
    if len(sys.argv) > 2:
        registry_path = sys.argv[2]
    
    print(f"\n[*] VALIDATING SERVICE NAMES IN GCP LOGS")
    print(f"    Project: {project_id}")
    print(f"    Registry: {registry_path}")
    print(f"    Lookback: 24 hours")
    
    # Load registry for recommendations
    with open(registry_path) as f:
        registry = json.load(f)
    
    # 1. Validate configured names
    print("\n" + "="*60)
    print("STEP 1: Validating configured GCP service names")
    print("="*60)
    validation_results = validate_gcp_names(registry_path, project_id, lookback_hours=24)
    
    # 2. Discover what's actually logging
    print("\n" + "="*60)
    print("STEP 2: Discovering actual logging types in GCP")
    print("="*60)
    discovered = validate_with_pod_name_pattern(project_id, namespace="production", lookback_hours=24)
    
    # 3. Generate recommendations
    if discovered:
        generate_registry_recommendations(discovered, registry)
    
    # 4. Summary
    print(f"\n{'='*60}")
    print("SUMMARY")
    print('='*60)
    
    total_validated = 0
    total_found = 0
    
    for service_name, gcp_results in validation_results.items():
        for gcp_name, result in gcp_results.items():
            total_validated += 1
            if result.get('found'):
                total_found += 1
    
    print(f"\nValidation Results:")
    print(f"  Total configured names tested: {total_validated}")
    print(f"  Names with logs found: {total_found}")
    print(f"  Names with NO logs: {total_validated - total_found}")
    
    # Save results
    output_file = 'artifacts/gcp_validation_results.json'
    os.makedirs('artifacts', exist_ok=True)
    
    with open(output_file, 'w') as f:
        json.dump({
            'timestamp': datetime.utcnow().isoformat(),
            'project_id': project_id,
            'validation_results': validation_results,
            'discovered_types': {k: v for k, v in discovered.items()},
        }, f, indent=2)
    
    print(f"\n[*] Full results saved to: {output_file}")
