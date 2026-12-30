"""
Investigation data event capture system.
Captures tool calls, LLM reasoning, findings, metrics, and evidence in real-time.
"""

import threading
import time
from typing import Dict, Any, List, Optional, Callable
from collections import defaultdict
from datetime import datetime


# Global event sink for investigation data
_DATA_EVENTS = threading.local()
_DATA_SUBSCRIBERS = {}
_SUBSCRIBER_LOCK = threading.RLock()


class DataEvent:
    """Represents a single data event during investigation."""
    
    def __init__(
        self,
        event_type: str,  # "tool_call", "llm_reasoning", "finding", "metric", "evidence", "issue"
        node_name: str,
        data: Dict[str, Any],
    ):
        self.timestamp = datetime.utcnow().isoformat() + "Z"
        self.event_type = event_type
        self.node_name = node_name
        self.data = data
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "type": self.event_type,
            "node": self.node_name,
            "data": self.data,
        }


def emit_data_event(
    investigation_id: str,
    event_type: str,
    node_name: str,
    data: Dict[str, Any],
) -> None:
    """
    Emit a data event during investigation.
    
    Args:
        investigation_id: Investigation ID
        event_type: Type of event (tool_call, llm_reasoning, finding, metric, evidence, issue)
        node_name: Name of node emitting event
        data: Event data (tool inputs/outputs, LLM reasoning, findings, etc.)
    """
    
    event = DataEvent(event_type, node_name, data)
    
    with _SUBSCRIBER_LOCK:
        if investigation_id not in _DATA_SUBSCRIBERS:
            return
        
        for callback in _DATA_SUBSCRIBERS[investigation_id]:
            try:
                callback(event.to_dict())
            except Exception:
                pass


def emit_tool_call(
    investigation_id: str,
    node_name: str,
    tool_name: str,
    input_params: Dict[str, Any],
    output_data: Dict[str, Any],
    duration: float,
) -> None:
    """
    Emit tool call event (API call to external service).
    
    Example:
        emit_tool_call(
            investigation_id="user123:session-456",
            node_name="gcp",
            tool_name="query_gcp_logs",
            input_params={"service": "order-service", "start": "..."},
            output_data={"logs": [...], "count": 47},
            duration=2.3
        )
    """
    
    emit_data_event(
        investigation_id,
        "tool_call",
        node_name,
        {
            "tool_name": tool_name,
            "input": input_params,
            "output": output_data,
            "duration": duration,
        }
    )


def emit_llm_reasoning(
    investigation_id: str,
    node_name: str,
    analysis_type: str,
    context: Dict[str, Any],
    reasoning_steps: List[str],
    conclusion: str,
    confidence: float,
) -> None:
    """
    Emit LLM analysis and reasoning event.
    
    Example:
        emit_llm_reasoning(
            investigation_id="...",
            node_name="rca_generation",
            analysis_type="Root Cause Analysis",
            context={
                "service": "order-service",
                "incident_time": "2026-06-04T11:05:00Z"
            },
            reasoning_steps=[
                "CPU spike at 11:05:00Z matches error spike",
                "Memory errors occur before pod restarts",
                "Deployment was 5 minutes before first error"
            ],
            conclusion="New code version has memory leak causing OOM → restart cycle",
            confidence=0.87
        )
    """
    
    emit_data_event(
        investigation_id,
        "llm_reasoning",
        node_name,
        {
            "type": analysis_type,
            "context": context,
            "reasoning": reasoning_steps,
            "conclusion": conclusion,
            "confidence": confidence,
        }
    )


def emit_finding(
    investigation_id: str,
    node_name: str,
    title: str,
    description: str,
    confidence: float,
    supporting_evidence: List[str],
    **metadata,
) -> None:
    """
    Emit finding event (discovered insight).
    
    Example:
        emit_finding(
            investigation_id="...",
            node_name="evidence_fusion",
            title="Resource Leak Detected",
            description="Memory usage increases by 10MB per request cycle",
            confidence=0.92,
            supporting_evidence=[
                "GCP metrics show steady memory increase",
                "Pod restarted after reaching 1.2GB",
                "Memory doesn't release after request completes"
            ],
            severity="critical",
            component="api-server"
        )
    """
    
    emit_data_event(
        investigation_id,
        "finding",
        node_name,
        {
            "title": title,
            "description": description,
            "confidence": confidence,
            "evidence": supporting_evidence,
            **metadata,
        }
    )


def emit_metric(
    investigation_id: str,
    node_name: str,
    metric_name: str,
    current_value: Any,
    baseline_value: Any,
    status: str,  # "normal", "elevated", "critical"
    unit: str = "",
    **details,
) -> None:
    """
    Emit metric event (observed metrics).
    
    Example:
        emit_metric(
            investigation_id="...",
            node_name="k8s",
            metric_name="CPU Utilization",
            current_value=95,
            baseline_value=35,
            status="critical",
            unit="%",
            threshold=80,
            duration="5m"
        )
    """
    
    emit_data_event(
        investigation_id,
        "metric",
        node_name,
        {
            "name": metric_name,
            "current": current_value,
            "baseline": baseline_value,
            "status": status,
            "unit": unit,
            **details,
        }
    )


def emit_evidence(
    investigation_id: str,
    node_name: str,
    description: str,
    source: str,
    confidence: float,
    timestamp: str = "",
    **details,
) -> None:
    """
    Emit evidence event (data point supporting RCA).
    
    Example:
        emit_evidence(
            investigation_id="...",
            node_name="gcp",
            description="47 errors in 7 minute window",
            source="GCP Cloud Logging",
            confidence=0.95,
            timestamp="2026-06-04T11:05:00Z",
            error_type="OutOfMemory",
            frequency="1 error every 9 seconds"
        )
    """
    
    emit_data_event(
        investigation_id,
        "evidence",
        node_name,
        {
            "description": description,
            "source": source,
            "confidence": confidence,
            "timestamp": timestamp or datetime.utcnow().isoformat() + "Z",
            **details,
        }
    )


def emit_issue(
    investigation_id: str,
    node_name: str,
    issue_type: str,
    description: str,
    severity: str,  # "critical", "high", "medium", "low"
    affected_component: str,
    recommended_action: str = "",
    **details,
) -> None:
    """
    Emit issue event (problem or anomaly detected).
    
    Example:
        emit_issue(
            investigation_id="...",
            node_name="anomaly_detection",
            issue_type="Memory Leak",
            description="Steady memory increase of 10MB per request cycle",
            severity="critical",
            affected_component="order-service-api",
            recommended_action="Analyze recent code changes for memory allocations",
            start_time="2026-06-04T11:05:00Z",
            impact="100% pod crash after 2 hours"
        )
    """
    
    emit_data_event(
        investigation_id,
        "issue",
        node_name,
        {
            "type": issue_type,
            "description": description,
            "severity": severity,
            "component": affected_component,
            "recommended_action": recommended_action,
            **details,
        }
    )


def subscribe_to_data_events(
    investigation_id: str,
    callback: Callable[[Dict[str, Any]], None],
) -> None:
    """
    Subscribe to data events from investigation.
    
    Args:
        investigation_id: Investigation ID
        callback: Function called with event dict
    """
    
    with _SUBSCRIBER_LOCK:
        if investigation_id not in _DATA_SUBSCRIBERS:
            _DATA_SUBSCRIBERS[investigation_id] = []
        _DATA_SUBSCRIBERS[investigation_id].append(callback)


def unsubscribe_from_data_events(
    investigation_id: str,
    callback: Callable,
) -> None:
    """Unsubscribe from data events."""
    
    with _SUBSCRIBER_LOCK:
        if investigation_id in _DATA_SUBSCRIBERS:
            if callback in _DATA_SUBSCRIBERS[investigation_id]:
                _DATA_SUBSCRIBERS[investigation_id].remove(callback)
            if not _DATA_SUBSCRIBERS[investigation_id]:
                del _DATA_SUBSCRIBERS[investigation_id]


def get_investigation_data_summary(investigation_id: str) -> Dict[str, Any]:
    """Get summary of all data collected for investigation."""
    
    with _SUBSCRIBER_LOCK:
        # This would be populated by subscribers storing data
        return {
            "tool_calls": 0,
            "llm_analyses": 0,
            "findings": 0,
            "evidence_items": 0,
            "issues": 0,
        }


class InvestigationDataBuffer:
    """Buffer for collecting investigation data stream."""
    
    def __init__(self, investigation_id: str, max_events: int = 1000):
        self.investigation_id = investigation_id
        self.max_events = max_events
        self.events = []
        self.lock = threading.RLock()
    
    def add_event(self, event: Dict[str, Any]) -> None:
        """Add event to buffer."""
        with self.lock:
            self.events.append(event)
            # Keep buffer size manageable
            if len(self.events) > self.max_events:
                self.events = self.events[-self.max_events:]
    
    def get_events(self, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get events, optionally filtered by type."""
        with self.lock:
            if event_type:
                return [e for e in self.events if e.get("type") == event_type]
            return list(self.events)
    
    def get_recent_events(self, count: int = 10) -> List[Dict[str, Any]]:
        """Get most recent N events."""
        with self.lock:
            return list(self.events[-count:])
    
    def summarize(self) -> Dict[str, int]:
        """Get summary stats."""
        with self.lock:
            summary = defaultdict(int)
            for event in self.events:
                event_type = event.get("type", "unknown")
                summary[event_type] += 1
            return dict(summary)


# Global data buffers per investigation
_INVESTIGATION_DATA_BUFFERS = {}
_BUFFERS_LOCK = threading.RLock()


def get_or_create_data_buffer(investigation_id: str) -> InvestigationDataBuffer:
    """Get or create data buffer for investigation."""
    
    with _BUFFERS_LOCK:
        if investigation_id not in _INVESTIGATION_DATA_BUFFERS:
            _INVESTIGATION_DATA_BUFFERS[investigation_id] = InvestigationDataBuffer(investigation_id)
        return _INVESTIGATION_DATA_BUFFERS[investigation_id]


def clear_data_buffer(investigation_id: str) -> None:
    """Clear data buffer after investigation completes."""
    
    with _BUFFERS_LOCK:
        _INVESTIGATION_DATA_BUFFERS.pop(investigation_id, None)
