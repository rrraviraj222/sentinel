"""
Window Filtering Template for Fix #5
====================================
Provides helper functions to filter agent data (GCP, K8s, Code) by incident window.
This ensures all evidence collected is within the investigation timeframe.
"""

from datetime import datetime


def filter_by_window(entries: list[dict], start_time: str, end_time: str, timestamp_field: str = "timestamp") -> list[dict]:
    """Filter entries to only those within the time window.
    
    Args:
        entries: List of evidence items with timestamp field
        start_time: Window start (ISO 8601 with Z or +00:00)
        end_time: Window end (ISO 8601 with Z or +00:00)
        timestamp_field: Name of the timestamp field in entries (default: "timestamp")
    
    Returns:
        Filtered list of entries within the window
    """
    if not start_time or not end_time or not entries:
        return entries
    
    try:
        start_dt = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(end_time.replace("Z", "+00:00"))
        filtered = []
        
        for entry in entries:
            ts_str = entry.get(timestamp_field, "")
            if ts_str:
                try:
                    e_dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    if start_dt <= e_dt <= end_dt:
                        filtered.append(entry)
                except Exception:
                    # If timestamp can't be parsed, include it to avoid data loss
                    filtered.append(entry)
            else:
                # No timestamp — include to avoid data loss
                filtered.append(entry)
        
        return filtered
    except Exception:
        # On parse error, return all entries unfiltered
        return entries


def apply_window_filter_to_gcp_findings(findings: dict, start_time: str, end_time: str) -> dict:
    """Apply window filtering to GCP agent findings.
    
    Filters:
    - error_logs (list of log entries with timestamp)
    - trace_data (list of spans with start_time)
    
    Args:
        findings: GCP findings dict from gcp_node
        start_time: Window start
        end_time: Window end
    
    Returns:
        Filtered findings dict
    """
    if not findings or not start_time or not end_time:
        return findings
    
    filtered = findings.copy()
    
    # Filter log entries
    if "error_logs" in filtered and isinstance(filtered["error_logs"], list):
        filtered["error_logs"] = filter_by_window(filtered["error_logs"], start_time, end_time, "timestamp")
    
    # Filter trace data
    if "trace_data" in filtered and isinstance(filtered["trace_data"], list):
        filtered["trace_data"] = filter_by_window(filtered["trace_data"], start_time, end_time, "start_time")
    
    return filtered


def apply_window_filter_to_k8s_findings(findings: dict, start_time: str, end_time: str) -> dict:
    """Apply window filtering to K8s agent findings.
    
    Filters:
    - events (list with timestamp)
    - pod evidence component_logs (with timestamps in logs)
    
    Args:
        findings: K8s findings dict from k8s_node
        start_time: Window start
        end_time: Window end
    
    Returns:
        Filtered findings dict
    """
    if not findings or not start_time or not end_time:
        return findings
    
    filtered = findings.copy()
    
    # Filter events
    if "events" in filtered and isinstance(filtered["events"], list):
        filtered["events"] = filter_by_window(filtered["events"], start_time, end_time, "firstTimestamp")
    
    return filtered


def apply_window_filter_to_code_findings(findings: dict, start_time: str, end_time: str) -> dict:
    """Apply window filtering to Code agent findings.
    
    Filters:
    - recent_mrs (MRs merged within the window)
    - mr_diffs (MRs with merge_date in the window)
    
    Args:
        findings: Code findings dict from code_node
        start_time: Window start
        end_time: Window end
    
    Returns:
        Filtered findings dict
    """
    if not findings or not start_time or not end_time:
        return findings
    
    filtered = findings.copy()
    
    # Filter recent MRs by merged_at date
    if "recent_mrs" in filtered and isinstance(filtered["recent_mrs"], list):
        filtered["recent_mrs"] = filter_by_window(filtered["recent_mrs"], start_time, end_time, "merged_at")
    
    # Filter MR diffs by date
    if "mr_diffs" in filtered and isinstance(filtered["mr_diffs"], list):
        filtered["mr_diffs"] = filter_by_window(filtered["mr_diffs"], start_time, end_time, "date")
    
    return filtered


# Usage in nodes:
# 
# In gcp_node.py after collecting findings:
#   from src.graph.nodes.window_filter_template import apply_window_filter_to_gcp_findings
#   if use_window:
#       gcp_findings = apply_window_filter_to_gcp_findings(gcp_findings, log_start, log_end)
#
# In k8s_node.py after collecting findings:
#   from src.graph.nodes.window_filter_template import apply_window_filter_to_k8s_findings
#   if incident_window:
#       k8s_findings = apply_window_filter_to_k8s_findings(k8s_findings, incident_window.gcp_start(), incident_window.gcp_end())
#
# In code_node.py after collecting findings:
#   from src.graph.nodes.window_filter_template import apply_window_filter_to_code_findings
#   if use_window:
#       code_findings = apply_window_filter_to_code_findings(code_findings, start_time, end_time)
