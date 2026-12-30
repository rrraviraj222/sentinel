import logging
import json
import time
from pathlib import Path
from datetime import datetime, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from langchain_aws import ChatBedrockConverse
from langchain_core.runnables import Runnable
from src.core.config import AWS_REGION, BEDROCK_MODEL_ID, BEDROCK_BASE_MODEL_ID, BEDROCK_PROVIDER, BEDROCK_TEMPERATURE, BEDROCK_MAX_TOKENS, AWS_BEDROCK_PROFILE, BEDROCK_REGION

logger = logging.getLogger(__name__)

_BEDROCK_CONFIG = Config(read_timeout=300, connect_timeout=10, retries={"max_attempts": 2})
_LLM_LOG_DIR = Path(__file__).resolve().parent.parent.parent / "artifacts" / "audit"


def _bedrock_session() -> boto3.Session:
    if AWS_BEDROCK_PROFILE:
        return boto3.Session(profile_name=AWS_BEDROCK_PROFILE, region_name=BEDROCK_REGION)
    
    # Create a completely isolated session for EKS IRSA
    session = boto3.Session(region_name=BEDROCK_REGION)
    
    # Fully clear credentials inside botocore components
    try:
        session._session.get_component('credential_provider').clear_cache()
    except Exception:
        pass
        
    try:
        session._session._credentials = None
    except Exception:
        pass
        
    return session


_chat_llm = None
_bedrock_session_cache = None


def _build_chat_llm_with_session(session: boto3.Session) -> ChatBedrockConverse:
    runtime_client = session.client("bedrock-runtime", region_name=BEDROCK_REGION, config=_BEDROCK_CONFIG)
    bedrock_client = session.client("bedrock", region_name=BEDROCK_REGION)
    
    # Register event hook to capture token usage from raw Bedrock responses
    runtime_client.meta.events.register("after-call.bedrock-runtime.Converse", _hook_bedrock_response)
    runtime_client.meta.events.register("after-call.bedrock-runtime.ConverseStream", _hook_bedrock_response)
    
    return ChatBedrockConverse(
        model=BEDROCK_MODEL_ID,
        client=runtime_client,
        bedrock_client=bedrock_client,
        base_model_id=BEDROCK_BASE_MODEL_ID or None,
        provider=BEDROCK_PROVIDER,
        temperature=BEDROCK_TEMPERATURE,
        max_tokens=BEDROCK_MAX_TOKENS,
    )


def _is_token_expired(e: Exception) -> bool:
    msg = str(e).lower()
    return "expiredtoken" in msg or "expired" in msg or "security token" in msg


def _log_llm_usage(response, latency_ms: float, caller: str = "") -> None:
    """Log LLM token usage to artifacts/audit/llm_calls.jsonl."""
    try:
        # Record OTel metrics for LLM calls
        from src.observability.otel_metrics import increment_llm_call, record_llm_latency
        increment_llm_call(model=BEDROCK_MODEL_ID or "bedrock")
        record_llm_latency(latency_ms, caller=caller, model=BEDROCK_MODEL_ID or "bedrock")
    except Exception:
        pass

    try:
        _LLM_LOG_DIR.mkdir(parents=True, exist_ok=True)
        
        # Get actual token counts from the thread-local tracker (set by boto3 event hook)
        input_tokens = _token_tracker.get("input_tokens", 0)
        output_tokens = _token_tracker.get("output_tokens", 0)
        model_id = _token_tracker.get("model_id", BEDROCK_MODEL_ID)
        
        # Reset tracker for next call
        _token_tracker.clear()
        
        # Fallback: try LangChain response metadata if tracker is empty
        if input_tokens == 0 and response is not None:
            # Path 1: usage_metadata (dict with input_tokens/output_tokens)
            usage_meta = getattr(response, "usage_metadata", None)
            if isinstance(usage_meta, dict):
                input_tokens = usage_meta.get("input_tokens", 0) or 0
                output_tokens = usage_meta.get("output_tokens", 0) or 0
            
            # Path 2: response_metadata.usage
            if input_tokens == 0:
                metadata = getattr(response, "response_metadata", None) or {}
                if isinstance(metadata, dict):
                    usage = metadata.get("usage", {})
                    input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
                    output_tokens = usage.get("output_tokens") or usage.get("completion_tokens") or 0
                    if metadata.get("model_name"):
                        model_id = metadata["model_name"]

        # Get investigation ID if available
        inv_id = ""
        try:
            from src.core.investigation_id import get_investigation_id
            inv_id = get_investigation_id() or ""
        except Exception:
            pass
        
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "model_id": model_id,
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "total_tokens": int(input_tokens) + int(output_tokens),
            "latency_ms": round(latency_ms, 1),
            "caller": caller,
            "investigation_id": inv_id,
        }

        # Feed into perf tracker
        try:
            from src.core.perf_tracker import get_tracker
            _t = get_tracker()
            if _t:
                _t.timings.append({"node": f"llm:{caller}", "duration_ms": round(latency_ms, 1)})
        except Exception:
            pass
        
        # Record token usage in OTel metrics
        try:
            from src.observability.otel_metrics import record_llm_tokens
            record_llm_tokens(
                input_tokens=int(input_tokens),
                output_tokens=int(output_tokens),
                caller=caller,
                model=str(model_id or BEDROCK_MODEL_ID),
                investigation_id=inv_id,
            )
        except Exception:
            pass
        
        with open(_LLM_LOG_DIR / "llm_calls.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
        
        # Ship to S3 in background thread (zero latency impact on investigation)
        import threading
        threading.Thread(target=_ship_llm_entry_to_s3, args=(entry,), daemon=True).start()
            
    except Exception:
        pass  # Token logging must never crash the app


# ── Token Tracker (captures actual usage from boto3 response) ─────────────────
_token_tracker: dict = {}


def _hook_bedrock_response(**kwargs):
    """boto3 event hook: fires after every Bedrock API call. Captures actual token usage."""
    global _token_tracker
    try:
        parsed = kwargs.get("parsed", {}) or {}
        usage = parsed.get("usage", {})
        if usage:
            _token_tracker = {
                "input_tokens": usage.get("inputTokens", 0),
                "output_tokens": usage.get("outputTokens", 0),
                "model_id": parsed.get("modelId", BEDROCK_MODEL_ID),
            }
    except Exception:
        pass


def _ship_llm_entry_to_s3(entry: dict) -> None:
    """Append a single LLM usage entry to the daily S3 log file.
    Uses S3 append pattern: download existing + append + re-upload.
    For high-volume, consider switching to Kinesis Firehose.
    """
    import os
    bucket = os.environ.get("S3_LOG_BUCKET", "")
    if not bucket:
        return

    import boto3
    region = os.environ.get("S3_LOG_REGION", "") or os.environ.get("AWS_REGION", "us-east-1")
    profile = os.environ.get("S3_LOG_PROFILE", "") or os.environ.get("AWS_BEDROCK_PROFILE", "")

    session = boto3.Session(profile_name=profile) if profile else boto3.Session()
    s3 = session.client("s3", region_name=region)

    today = datetime.now(timezone.utc).strftime("%Y/%m/%d")
    s3_key = f"rca-logs/audit/llm_calls/{today}/llm_calls.jsonl"

    # Append: get existing content, add new line, put back
    existing = b""
    try:
        resp = s3.get_object(Bucket=bucket, Key=s3_key)
        existing = resp["Body"].read()
    except Exception:
        pass  # File doesn't exist yet today — that's fine

    new_line = (json.dumps(entry, default=str) + "\n").encode("utf-8")
    s3.put_object(
        Bucket=bucket,
        Key=s3_key,
        Body=existing + new_line,
        ContentType="application/x-ndjson",
    )


class _RetryLLMProxy:
    def __init__(self):
        self._llm: ChatBedrockConverse | None = None
        self._session: boto3.Session | None = None

    def _get_llm(self) -> ChatBedrockConverse:
        if self._llm is None:
            self._session = _bedrock_session()
            self._llm = _build_chat_llm_with_session(self._session)
        return self._llm

    def _reset(self):
        self._llm = None
        self._session = None
        logger.info("Reset LLM client and session")

    def _retry_on_expiry(self, func, *args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (ClientError, Exception) as e:
            if _is_token_expired(e):
                logger.warning(f"Token expired — rebuilding client and retrying")
                self._reset()
                return func(*args, **kwargs)
            raise

    def invoke(self, *args, **kwargs):
        start = time.perf_counter()
        result = self._retry_on_expiry(self._get_llm().invoke, *args, **kwargs)
        latency_ms = (time.perf_counter() - start) * 1000
        _log_llm_usage(result, latency_ms, caller="invoke")
        return result

    def bind_tools(self, *args, **kwargs):
        return self._retry_on_expiry(self._get_llm().bind_tools, *args, **kwargs)

    def with_structured_output(self, schema, **kwargs):
        proxy = self
        schema_name = getattr(schema, "__name__", str(schema)[:40])
        
        class RetryableStructuredChain(Runnable):
            def invoke(self, input_val, config=None):
                global _token_tracker
                _token_tracker.clear()  # Clear before call so we get fresh data
                start = time.perf_counter()
                try:
                    result = proxy._get_llm().with_structured_output(schema, **kwargs).invoke(input_val, config)
                except Exception as e:
                    if _is_token_expired(e):
                        logger.warning("Token expired in structured output, resetting and waiting for EKS token sync...")
                        proxy._reset()
                        # Give EKS IRSA 10 seconds to update the token file on disk
                        time.sleep(10)
                        result = proxy._get_llm().with_structured_output(schema, **kwargs).invoke(input_val, config)
                    else:
                        raise
                latency_ms = (time.perf_counter() - start) * 1000
                # For structured output, result is Pydantic (no usage_metadata).
                # Token data comes from the boto3 hook (_token_tracker).
                _log_llm_usage(None, latency_ms, caller=f"structured:{schema_name}")
                return result
        
        return RetryableStructuredChain()

    def __or__(self, other):
        return self._get_llm() | other

    def __ror__(self, other):
        return other | self._get_llm()

    def __getattr__(self, name):
        return getattr(self._get_llm(), name)


def get_chat_llm() -> _RetryLLMProxy:
    global _chat_llm
    if _chat_llm is None:
        _chat_llm = _RetryLLMProxy()
    return _chat_llm


def reset_chat_llm():
    global _chat_llm
    if _chat_llm and isinstance(_chat_llm, _RetryLLMProxy):
        _chat_llm._reset()
    else:
        _chat_llm = None
    # Also clear the streamlit graph cache
    try:
        import streamlit as st
        st.cache_resource.clear()
    except Exception:
        pass


_bedrock_runtime = None


def get_bedrock_runtime():
    global _bedrock_runtime
    if _bedrock_runtime is None:
        session = _bedrock_session()
        _bedrock_runtime = session.client("bedrock-runtime", region_name=BEDROCK_REGION, config=_BEDROCK_CONFIG)
    return _bedrock_runtime


def _reset_bedrock_runtime():
    global _bedrock_runtime
    _bedrock_runtime = None


def invoke_chain_with_retry(chain: Runnable, input_data: dict, max_retries: int = 3) -> dict:
    """Global wrapper for chain.invoke() that handles token expiry retry.
    
    Usage:
        result = invoke_chain_with_retry(my_chain, {"query": "..."})
    """
    retry_count = 0
    while retry_count <= max_retries:
        try:
            return chain.invoke(input_data)
        except Exception as e:
            if _is_token_expired(e) and retry_count < max_retries:
                wait = 3 * (retry_count + 1)
                logger.warning(f"Token expired in chain.invoke (attempt {retry_count + 1}/{max_retries}), waiting {wait}s before retry...")
                _reset_all_clients()
                time.sleep(wait)
                retry_count += 1
            else:
                raise


def invoke_bedrock_raw(prompt: str, max_tokens: int = 300) -> str:
    try:
        return _invoke_bedrock(prompt, max_tokens)
    except Exception as e:
        if _is_token_expired(e):
            _reset_all_clients()
            return _invoke_bedrock(prompt, max_tokens)
        raise


def _reset_all_clients():
    global _chat_llm, _bedrock_runtime
    logger.warning("Resetting all Bedrock clients due to expired credentials")
    if _chat_llm and isinstance(_chat_llm, _RetryLLMProxy):
        _chat_llm._reset()
    _bedrock_runtime = None
    # Clear streamlit cache to force graph rebuild
    try:
        import streamlit as st
        st.cache_resource.clear()
    except Exception:
        pass


def _invoke_bedrock(prompt: str, max_tokens: int) -> str:
    client = get_bedrock_runtime()
    resp = client.converse(
        modelId=BEDROCK_MODEL_ID,
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig={"maxTokens": max_tokens, "temperature": BEDROCK_TEMPERATURE},
    )
    return resp["output"]["message"]["content"][0]["text"].strip()
