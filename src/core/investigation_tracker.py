"""
Real-time investigation progress tracking.
Tracks which node is executing and streams updates to UI.
"""

import threading
import time
from typing import Optional, Dict, Any
from collections import defaultdict

# Global event sink for streaming node progress
_NODE_PROGRESS = threading.local()
_PROGRESS_SUBSCRIBERS = {}
_SUBSCRIBER_LOCK = threading.RLock()


# Human-readable labels for nodes
STAGE_LABELS = {
    # Input & context
    "parse_input": "Parsing query",
    "context_followup": "Gathering context",
    "user_memory_load": "Loading history",
    "environment_resolution": "Resolving environment",
    "environment_confirmation": "Confirming environment",
    "registry_build": "Building service registry",
    "entity_resolution": "Resolving service entity",
    "entity_validation": "Validating service",
    "entity_confirmation": "Confirming service",
    "registry_learning": "Learning registry updates",
    "k8s_container_resolution": "Resolving containers",
    "context_resolver": "Finalizing context",
    
    # Intent & routing
    "logs_chat": "Fetching logs",
    "rca_summary": "Generating summary",
    "final_rca": "Generating recommendations",
    "set_direct_mode": "Routing to agent",
    
    # Validation & planning
    "validate_registry": "Validating registry",
    "start_investigation": "Starting investigation",
    "service_profile": "Loading service profile",
    "topology_refresh": "Refreshing topology",
    "correlation": "Analyzing correlations",
    "investigation_planner": "Planning investigation",
    "resolve_components": "Resolving components",
    
    # Data collection (parallel)
    "t0_root_candidate": "Finding root cause candidate",
    "timeline_builder": "Building timeline",
    "gcp": "Querying GCP logs",
    "k8s": "Querying Kubernetes",
    "code": "Analyzing code changes",
    "rabbitmq": "Checking RabbitMQ state",
    "knowledge": "Searching knowledge base",
    "trace_investigation": "Analyzing traces",
    
    # Evidence processing
    "investigation_barrier": "Waiting for evidence",
    "collect_findings": "Collecting findings",
    "evidence_ranking": "Ranking evidence",
    "normalize_evidence": "Normalizing evidence",
    "replan": "Replanning investigation",
    "detect_t0": "Detecting T0 events",
    "trace_comparison": "Comparing traces",
    "dependency_pivot": "Analyzing dependencies",
    "review_board": "Reviewing findings",
    "blast_radius_detector": "Detecting blast radius",
    "budget_check": "Checking budget",
    "trace_analysis": "Analyzing traces",
    "temporal_evidence": "Analyzing temporal patterns",
    "causal_scoring": "Scoring causality",
    "build_causal_graph": "Building causal graph",
    "predictive_analysis": "Predictive analysis",
    "evidence_registry": "Evidence registry",
    "broaden_investigation": "Broadening investigation",
    "evidence_fusion": "Fusing evidence",
    "evidence_confidence": "Calculating confidence",
    
    # Analysis & synthesis
    "blast_radius": "Blast radius analysis",
    "draft_rca": "Drafting RCA",
    "reflection": "Reviewing RCA",
    "fix_rca": "Fixing RCA",
    "validate_rca": "Validating RCA",
    "rca_quality_grader": "Grading RCA quality",
    
    # Finalization
    "escalation_decision": "Decision making",
    "rank_recommendations": "Ranking recommendations",
    "historical_learning": "Learning from incident",
    "save_incident_memory": "Saving memory",
    "direct_answer": "Generating answer",
    
    # Retries & utilities
    "prepare_retry": "Preparing retry",
    "similar_incidents": "Finding similar incidents",
    "budget": "Budget analysis",
    "replan_node": "Replanning",
}


class NodeProgress:
    """Tracks progress of a single node execution."""
    
    def __init__(self, node_name: str):
        self.node_name = node_name
        self.label = STAGE_LABELS.get(node_name, node_name)
        self.start_time = time.time()
        self.end_time: Optional[float] = None
        self.duration: float = 0
        self.status = "running"  # running, completed, error
        self.error: Optional[str] = None
    
    def complete(self):
        self.end_time = time.time()
        self.duration = self.end_time - self.start_time
        self.status = "completed"
    
    def fail(self, error: str):
        self.end_time = time.time()
        self.duration = self.end_time - self.start_time
        self.status = "error"
        self.error = error
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "node": self.node_name,
            "label": self.label,
            "duration": f"{self.duration:.2f}s" if self.duration > 0 else "...",
            "status": self.status,
        }


def track_node_start(node_name: str, investigation_id: str) -> None:
    """Called when a node starts executing."""
    with _SUBSCRIBER_LOCK:
        if investigation_id not in _PROGRESS_SUBSCRIBERS:
            return
        
        progress = NodeProgress(node_name)
        
        for callback in _PROGRESS_SUBSCRIBERS[investigation_id]:
            try:
                callback("node_started", progress.to_dict())
            except Exception:
                pass


def track_node_end(node_name: str, investigation_id: str, error: Optional[str] = None) -> None:
    """Called when a node completes executing."""
    with _SUBSCRIBER_LOCK:
        if investigation_id not in _PROGRESS_SUBSCRIBERS:
            return
        
        progress = NodeProgress(node_name)
        if error:
            progress.fail(error)
        else:
            progress.complete()
        
        for callback in _PROGRESS_SUBSCRIBERS[investigation_id]:
            try:
                callback("node_ended", progress.to_dict())
            except Exception:
                pass


def subscribe_to_progress(investigation_id: str, callback) -> None:
    """Subscribe to progress updates for an investigation."""
    with _SUBSCRIBER_LOCK:
        if investigation_id not in _PROGRESS_SUBSCRIBERS:
            _PROGRESS_SUBSCRIBERS[investigation_id] = []
        _PROGRESS_SUBSCRIBERS[investigation_id].append(callback)


def unsubscribe_from_progress(investigation_id: str, callback) -> None:
    """Unsubscribe from progress updates."""
    with _SUBSCRIBER_LOCK:
        if investigation_id in _PROGRESS_SUBSCRIBERS:
            if callback in _PROGRESS_SUBSCRIBERS[investigation_id]:
                _PROGRESS_SUBSCRIBERS[investigation_id].remove(callback)
            if not _PROGRESS_SUBSCRIBERS[investigation_id]:
                del _PROGRESS_SUBSCRIBERS[investigation_id]


def get_node_label(node_name: str) -> str:
    """Get human-readable label for a node."""
    return STAGE_LABELS.get(node_name, node_name)
