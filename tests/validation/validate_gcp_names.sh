#!/bin/bash
# Validate GCP service names by querying logs using gcloud CLI
# Usage: ./validate_gcp_names.sh <project_id> <namespace>

PROJECT_ID=${1:-$(gcloud config get-value project)}
NAMESPACE=${2:-production}
LOOKBACK="24h"

echo "=========================================="
echo "GCP Service Name Validation"
echo "=========================================="
echo "Project: $PROJECT_ID"
echo "Namespace: $NAMESPACE"
echo "Lookback: $LOOKBACK"
echo ""

# Service names to validate from registry
SERVICES=(
  "order-service-compute"
  "order-service-outbox"
  "order-service-api"
  "order-service-query"
)

echo "Testing each service name for logs..."
echo ""

FOUND=0
NOT_FOUND=0

for service in "${SERVICES[@]}"; do
  echo "Testing: $service"
  
  # Query using gcloud
  QUERY="resource.type=\"k8s_container\" AND resource.labels.namespace_name=\"$NAMESPACE\" AND jsonPayload.type=\"$service\" AND timestamp>=-${LOOKBACK}"
  
  COUNT=$(gcloud logging read "$QUERY" --project="$PROJECT_ID" --limit=1 --format="value(timestamp)" 2>/dev/null | wc -l)
  
  if [ "$COUNT" -gt 0 ]; then
    echo "  [OK] FOUND logs"
    LATEST=$(gcloud logging read "$QUERY" --project="$PROJECT_ID" --limit=1 --format="value(timestamp)" 2>/dev/null | head -1)
    echo "  Latest: $LATEST"
    ((FOUND++))
  else
    echo "  [X] NO LOGS FOUND"
    ((NOT_FOUND++))
  fi
  echo ""
done

echo "=========================================="
echo "SUMMARY"
echo "=========================================="
echo "Total tested: $((FOUND + NOT_FOUND))"
echo "Found: $FOUND"
echo "Not found: $NOT_FOUND"
echo ""

if [ $NOT_FOUND -gt 0 ]; then
  echo "[!] WARNING: $NOT_FOUND service names have no logs"
  echo "    Check if these services are running or if names are incorrect"
fi
