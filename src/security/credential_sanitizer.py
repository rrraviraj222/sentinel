import re
from typing import Any


class CredentialSanitizer:
    SENSITIVE_KEYS = {
        'token', 'password', 'secret', 'api_key', 'apikey',
        'access_key', 'private_key', 'credential', 'auth',
        'authorization', 'bearer', 'aws_secret', 'aws_access',
        'gcp_key', 'gitlab_token', 'bedrock', 'key', 'pwd'
    }
    
    SENSITIVE_PATTERNS = [
        r'glpat-[a-zA-Z0-9_-]+',
        r'AKIA[0-9A-Z]{16}',
        r'aws_secret_access_key\s*=\s*[^\s]+',
        r'-----BEGIN PRIVATE KEY-----.*?-----END PRIVATE KEY-----',
        r'Bearer\s+[a-zA-Z0-9_.-]+',
        r'Authorization:\s*[^\n]+',
    ]

    @staticmethod
    def is_sensitive_key(key: str) -> bool:
        key_lower = str(key).lower()
        return any(s in key_lower for s in CredentialSanitizer.SENSITIVE_KEYS)

    @staticmethod
    def is_sensitive_value(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        
        value_lower = value.lower()
        
        if len(value) > 200:
            return True
        
        if any(pattern in value_lower for pattern in ['-----begin', 'private key', 'secret']):
            return True
        
        for pattern in CredentialSanitizer.SENSITIVE_PATTERNS:
            if re.search(pattern, value, re.IGNORECASE | re.DOTALL):
                return True
        
        return False

    @staticmethod
    def sanitize_value(key: str, value: Any) -> str:
        if value is None:
            return "None"
        
        value_str = str(value)
        
        if CredentialSanitizer.is_sensitive_key(key) or CredentialSanitizer.is_sensitive_value(value):
            return "***REDACTED***"
        
        if isinstance(value, str) and len(value) > 500:
            return value[:100] + "...[truncated]"
        
        return value_str

    @staticmethod
    def sanitize_dict(data: dict) -> dict:
        if not isinstance(data, dict):
            return data
        
        sanitized = {}
        for k, v in data.items():
            if isinstance(v, dict):
                sanitized[k] = CredentialSanitizer.sanitize_dict(v)
            elif isinstance(v, (list, tuple)):
                sanitized[k] = [
                    CredentialSanitizer.sanitize_dict(item) if isinstance(item, dict) 
                    else CredentialSanitizer.sanitize_value(k, item)
                    for item in v
                ]
            else:
                sanitized[k] = CredentialSanitizer.sanitize_value(k, v)
        return sanitized

    @staticmethod
    def sanitize_message(message: str) -> str:
        if not isinstance(message, str):
            return str(message)
        
        sanitized = message
        for pattern in CredentialSanitizer.SENSITIVE_PATTERNS:
            sanitized = re.sub(pattern, '***REDACTED***', sanitized, flags=re.IGNORECASE | re.DOTALL)
        
        return sanitized
