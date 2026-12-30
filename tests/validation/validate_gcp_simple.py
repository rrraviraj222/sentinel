#!/usr/bin/env python3
"""
Simple validation: manually test each service name with gcloud commands.
Just shows you what to run - you execute it in PowerShell/Command Prompt.
"""

import json
import sys

def main():
    registry_path = sys.argv[1] if len(sys.argv) > 1 else 'data/service_registry.json'
    project_id = sys.argv[2] if len(sys.argv) > 2 else 'my-gcp-project-prod'
    namespace = sys.argv[3] if len(sys.argv) > 3 else 'production'
    
    with open(registry_path) as f:
        registry = json.load(f)
    
    commands = []
    
    # Find all GCP names
    for ns_name, ns_data in registry.items():
        if 'services' not in ns_data or ns_name != namespace.replace('-', '_'):
            continue
        
        for service_name, service_data in ns_data['services'].items():
            gcp_names = service_data.get('gcp', [])
            
            for gcp_name in gcp_names:
                cmd = (
                    f'gcloud logging read '
                    f'"jsonPayload.type=\"{gcp_name}\" AND resource.labels.namespace_name=\"{namespace}\" AND timestamp>=-24h" '
                    f'--project={project_id} --limit=5 --format=json'
                )
                commands.append((service_name, gcp_name, cmd))
    
    # Also check order-service specifically
    for gcp_name in ['order-service-compute', 'order-service-outbox', 'order-service-api', 'order-service-query']:
        cmd = (
            f'gcloud logging read '
            f'"jsonPayload.type=\"{gcp_name}\" AND resource.labels.namespace_name=\"{namespace}\" AND timestamp>=-24h" '
            f'--project={project_id} --limit=5 --format=json'
        )
    
if __name__ == "__main__":
    main()
