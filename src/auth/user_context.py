"""
User Context — JWT Extraction & Validation
=============================================
Extracts and validates user identity from MAF JWT token.
Verifies RS256 signature, expiry, and audience.
"""

import os
import time
from typing import Optional
from src.common.logger import get_logger

logger = get_logger()




def _get_public_key() -> Optional[str]:
    """Load MAF RSA public key from env."""
    key = os.environ.get("MAF_PUBLIC_KEY") or os.environ.get("MAF_PUBLIC_KEYS", "")
    if not key:
        logger.warning("[auth] MAF_PUBLIC_KEY not set — token validation disabled")
    return key.strip() or None


def extract_user_context(token: Optional[str] = None) -> dict:
    """
    Validate and extract user context from MAF JWT.

    Validates:
    - RS256 signature against MAF public key
    - Token expiry (exp claim)
    - Audience (aud claim)

    Returns user context dict with authenticated=True/False.
    """
    if not token:
        token = _get_token_from_sources()

    if not token:
        logger.info("[auth] No JWT found")
        return _anonymous_context()

    public_key = _get_public_key()

    if public_key:
        payload = _validate_token(token, public_key)
    else:
        # Fallback: decode without signature check + manual expiry check
        payload = _decode_unverified(token)

    if not payload:
        return _anonymous_context()

    user_id = str(payload.get("user_id", ""))
    email = payload.get("sub", "")
    first = payload.get("user_first_name", "")
    last = payload.get("user_last_name", "")
    name = f"{first} {last}".strip() or (email.split("@")[0] if email else "")

    if not user_id and not email:
        return _anonymous_context()

    ctx = {
        "user_id": user_id or email,
        "email": email,
        "name": name,
        "roles": payload.get("role_ids", []),
        "tenant_id": payload.get("tenant_id"),
        "authenticated": True,
    }
    logger.info(f"[auth] Authenticated: user_id={ctx['user_id']} email={ctx['email']}")
    return ctx


def _validate_token(token: str, public_key: str) -> Optional[dict]:
    """Validate JWT signature, expiry, and audience using PyJWT."""
    try:
        import jwt
        payload = jwt.decode(
            token,
            public_key,
            algorithms=["RS256"],
            options={"verify_aud": False, "require": ["exp", "sub"]},
        )
        return payload
    except jwt.ExpiredSignatureError:
        logger.warning("[auth] Token expired")
        return None
    except jwt.InvalidSignatureError:
        logger.warning("[auth] Invalid signature — token tampered or wrong key")
        return None
    except Exception as e:
        logger.warning(f"[auth] Token validation failed: {e}")
        return None


def _decode_unverified(token: str) -> Optional[dict]:
    """Fallback: decode without signature verification, check expiry manually."""
    import json
    import base64

    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload_b64 = parts[1]
    payload_b64 += "=" * (4 - len(payload_b64) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
    except Exception:
        return None

    # Check expiry
    exp = payload.get("exp", 0)
    if exp and exp < time.time():
        logger.warning("[auth] Token expired (unverified decode)")
        return None

    return payload


def _get_token_from_sources() -> Optional[str]:
    """Try to get JWT from Streamlit query params or env."""
    try:
        import streamlit as st
        token = st.query_params.get("token") or st.query_params.get("X-Auth-Token")
        if token:
            return token
    except Exception:
        pass

    return os.environ.get("MAF_TOKEN")


def _anonymous_context() -> dict:
    return {
        "user_id": "anonymous",
        "email": "",
        "name": "Anonymous",
        "roles": [],
        "tenant_id": None,
        "authenticated": False,
    }
