import re
from typing import Optional


class InputValidator:
    
    @staticmethod
    def validate_service_name(name: str) -> bool:
        if not name or len(name) > 255:
            return False
        return bool(re.match(r'^[a-zA-Z0-9._-]+$', name))

    @staticmethod
    def validate_namespace(ns: str) -> bool:
        if not ns or len(ns) > 63:
            return False
        return bool(re.match(r'^[a-z0-9-]+$', ns))

    @staticmethod
    def validate_time_range(range_str: str) -> bool:
        if not range_str:
            return False
        return bool(re.match(r'^(\d+)([mhd])$', range_str))

    @staticmethod
    def validate_trace_id(trace_id: str) -> bool:
        if not trace_id or len(trace_id) < 10:
            return False
        return bool(re.match(r'^[a-f0-9:-]+$', trace_id))

    @staticmethod
    def validate_pod_name(pod_name: str) -> bool:
        if not pod_name or len(pod_name) > 253:
            return False
        return bool(re.match(r'^[a-z0-9]([a-z0-9-]*[a-z0-9])?$', pod_name))

    @staticmethod
    def validate_deployment_name(name: str) -> bool:
        if not name or len(name) > 253:
            return False
        return bool(re.match(r'^[a-z0-9]([a-z0-9-]*[a-z0-9])?$', name))

    @staticmethod
    def validate_container_name(name: str) -> bool:
        if not name or len(name) > 63:
            return False
        return bool(re.match(r'^[a-z0-9]([a-z0-9-]*[a-z0-9])?$', name))

    @staticmethod
    def validate_label_selector(selector: str) -> bool:
        if not selector:
            return True
        if len(selector) > 1000:
            return False
        valid_chars = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0-9_=,!')
        return all(c in valid_chars or c.isspace() for c in selector)

    @staticmethod
    def validate_gcp_project_id(project_id: str) -> bool:
        if not project_id or len(project_id) > 30:
            return False
        return bool(re.match(r'^[a-z0-9:-]+$', project_id))

    @staticmethod
    def validate_gcp_log_filter(log_filter: str) -> bool:
        if not log_filter:
            return False
        if len(log_filter) > 5000:
            return False
        forbidden = ['`', 'system(', 'exec(', '__import__']
        return not any(f in log_filter for f in forbidden)

    @staticmethod
    def validate_query(query: str, max_length: int = 10000) -> bool:
        if not query or len(query) > max_length:
            return False
        if query.count('\'') % 2 != 0 or query.count('"') % 2 != 0:
            return False
        return True

    @staticmethod
    def sanitize_service_name(name: str) -> Optional[str]:
        if InputValidator.validate_service_name(name):
            return name
        return None

    @staticmethod
    def sanitize_namespace(ns: str) -> Optional[str]:
        if InputValidator.validate_namespace(ns):
            return ns
        return None

    @staticmethod
    def sanitize_pod_name(name: str) -> Optional[str]:
        if InputValidator.validate_pod_name(name):
            return name
        return None
