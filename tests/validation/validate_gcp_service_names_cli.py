#!/usr/bin/env python3
"""
Validate GCP service names by querying logs using gcloud CLI.
No extra dependencies needed - uses gcloud command line.
"""

import json
import subprocess
import sys
from datetime import datetime

def run_gcloud_query(project_id, service_name, namespace="production", lookback="24h"):
    """Query GCP logs using gcloud CLI for a service name"""
    
    query = (
        f'resource.type="k8s_container" '
        f'AND resource.labels.namespace_name="{namespace}" '
        f'AND jsonPayload.type="{service_name}" '
        f'AND timestamp>=-{lookback}'
    )
    
    try:
        # Get count
        result = subprocess.run(
            ['gcloud', 'logging', 'read', query, 
             f'--project={project_id}',
             '--limit=10',
             '--format=json'],
            capture_output=True,
            text=True,
            timeout=30
        )
        
        if result.returncode == 0:
            entries = json.loads(result.stdout) if result.stdout.strip() else []
            return {
                'found': len(entries) > 0,
                'count': len(entries),
                'latest': entries[0]['timestamp'] if entries else None,
                'error': None
            }
        else:
            return {
                'found': False,
                'count': 0,
                'latest': None,
                'error': result.stderr
            }
    except Exception as e:
        return {
            'found': False,
            'count': 0,
            'latest': None,
            'error': str(e)
        }

def validate_registry_services(project_id, registry_path, namespace="production"):
    """Validate all services in registry"""
    
    with open(registry_path) as f:
        registry = json.load(f)
    
    results = {}
    
    for ns_name, ns_data in registry.items():
        if 'services' not in ns_data:
            continue
        
        print(f"\n{'='*60}")
        print(f"Namespace: {ns_name}")
        print('='*60)
        
        for service_name, service_data in ns_data['services'].items():
            gcp_names = service_data.get('gcp', [])
            
            if not gcp_names:
                print(f"\n  [!] {service_name}: NO GCP NAMES")
                continue
            
            results[service_name] = {}
            
            for gcp_name in gcp_names:
                print(f"\n  Testing: {gcp_name}", end="", flush=True)
                
                result = run_gcloud_query(project_id, gcp_name, namespace)
                results[service_name][gcp_name] = result
                
                if result['found']:
                    print(f" [OK] Found {result['count']} logs (latest: {result['latest']})")
                elif result['error']:
                    print(f" [!] ERROR: {result['error']}")
                else:
                    print(f" [X] NO LOGS")
    
    return results

def discover_all_logging_types(project_id, namespace="production"):
    """Discover all unique jsonPayload.type values currently logging"""
    
    print(f"\n{'='*60}")
    print(f"DISCOVERY: Finding all logging types in {namespace}")
    print('='*60)
    
    query = (
        f'resource.type="k8s_container" '
        f'AND resource.labels.namespace_name="{namespace}" '
        f'AND jsonPayload.type!="" '
        f'AND timestamp>=-24h'
    )
    
    print(f"\nQuerying all logs...", end="", flush=True)
    
    try:
        result = subprocess.run(
            ['gcloud', 'logging', 'read', query,
             f'--project={project_id}',
             '--limit=1000',
             '--format=json'],
            capture_output=True,
            text=True,
            timeout=60
        )
        
        if result.returncode != 0:
            print(f" [X] Query failed")
            return {}
        
        entries = json.loads(result.stdout) if result.stdout.strip() else []
        print(f" [OK] Got {len(entries)} entries")
        
        # Extract unique types
        unique_types = {}
        for entry in entries:
            if entry.get('jsonPayload', {}).get('type'):
                log_type = entry['jsonPayload']['type']
                if log_type not in unique_types:
                    unique_types[log_type] = {'count': 0, 'latest': entry.get('timestamp')}
                unique_types[log_type]['count'] += 1
                unique_types[log_type]['latest'] = entry.get('timestamp')
        
        print(f"\nFound {len(unique_types)} unique logging types:\n")
        for log_type in sorted(unique_types.keys()):
            info = unique_types[log_type]
            print(f"  * {log_type}")
            print(f"    Count: {info['count']}, Latest: {info['latest']}")
        
        return unique_types
    
    except Exception as e:
        print(f" [X] Error: {e}")
        return {}

if __name__ == "__main__":
    project_id = sys.argv[1] if len(sys.argv) > 1 else None
    registry_path = sys.argv[2] if len(sys.argv) > 2 else 'data/service_registry.json'
    
    if not project_id:
        # Try to get from gcloud config
        result = subprocess.run(
            ['gcloud', 'config', 'get-value', 'project'],
            capture_output=True,
            text=True
        )
        project_id = result.stdout.strip()
    
    print(f"\n[*] VALIDATING GCP SERVICE NAMES")
    print(f"    Project: {project_id}")
    print(f"    Registry: {registry_path}")
    
    # Step 1: Validate configured names
    print(f"\n{'='*60}")
    print("STEP 1: Testing configured service names")
    print('='*60)
    validation_results = validate_registry_services(project_id, registry_path)
    
    # Step 2: Discover what's actually logging
    discovered = discover_all_logging_types(project_id)
    
    # Step 3: Summary
    print(f"\n{'='*60}")
    print("SUMMARY")
    print('='*60)
    
    total = 0
    found = 0
    
    for service_name, gcp_results in validation_results.items():
        for gcp_name, result in gcp_results.items():
            total += 1
            if result.get('found'):
                found += 1
    
    print(f"\nValidation Results:")
    print(f"  Total tested: {total}")
    print(f"  Found: {found}")
    print(f"  Not found: {total - found}")
    
    # Step 4: Recommendations
    if discovered:
        discovered_set = set(discovered.keys())
        configured_set = set()
        
        for service_data in validation_results.values():
            configured_set.update(service_data.keys())
        
        missing = discovered_set - configured_set
        if missing:
            print(f"\n[!] These types are logging but NOT in registry:")
            for t in sorted(missing):
                print(f"    * {t}")
    
    print(f"\n[*] Done")
