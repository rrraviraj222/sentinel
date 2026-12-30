#!/usr/bin/env python3
from google.cloud import logging_v2
from datetime import datetime, timedelta, timezone

client = logging_v2.Client(project="my-gcp-project-prod")

services = ["order-service-outbox", "order-service-query"]
since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

for svc in services:
    query = f'jsonPayload.type="{svc}" AND resource.labels.namespace_name="production" AND timestamp>="{since}"'
    print(f"\n{'='*60}")
    print(f"Testing: {svc}")
    print(f"{'='*60}")
    
    try:
        entries = list(client.list_entries(filter_=query, max_results=3, page_size=3))
        if entries:
            print(f"[OK] FOUND {len(entries)} log entries")
            for i, entry in enumerate(entries[:1], 1):
                print(f"  Sample {i}: {entry.payload.get('message', 'N/A')[:80]}")
        else:
            print(f"[NONE] NO logs found for {svc}")
    except Exception as e:
        print(f"[ERROR] {e}")
