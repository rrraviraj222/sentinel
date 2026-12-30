"""
Priority Evidence Compressor
==============================
Sorts and filters evidence by signal strength before sending to LLM nodes.
Replaces blind character truncation with priority-based compression.
"""

import json
import re
from hashlib import md5

from src.common.logger import get_logger

logger = get_logger()

# ── Signal patterns by priority ──

HIGH_PATTERNS = [
    r"error", r"critical", r"fatal",
    r"stack\s*trace", r"traceback", r"exception",
    r"postgres|pg_|sql.*error|db.*exception|deadlock",
    r"grpc.*fail|grpc.*unavailable|grpc.*deadline",
    r"timeout|deadline\s*exceeded",
    r"oomkill|oom\s*kill|crashloopbackoff|crash\s*loop",
    r"deploy.*fail|rollout.*fail|image.*pull.*fail",
    r"restart.*spike|restart\s*count",
    r"5\d{2}\s|status[=: ]*5\d{2}",
]

MEDIUM_PATTERNS = [
    r"warn|warning",
    r"probe.*fail|liveness.*fail|readiness.*fail",
    r"cpu.*spike|memory.*spike|mem.*pressure",
    r"latency.*spike|p99.*spike|p95.*spike",
    r"retry|retries|backoff",
    r"hpa|resource.*pressure|throttl",
]

LOW_PATTERNS = [
    r"^info\b|level[=: ]*info",
    r"healthy|running|ready",
    r"request.*complet|200\s|status[=: ]*200",
]


def _score_item(text: str) -> int:
    """Return priority score: 3=HIGH, 2=MEDIUM, 1=LOW."""
    lower = text.lower()
    for p in HIGH_PATTERNS:
        if re.search(p, lower):
            return 3
    for p in MEDIUM_PATTERNS:
        if re.search(p, lower):
            return 2
    return 1


def _fingerprint(text: str) -> str:
    """Short hash for deduplication."""
    normalized = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}[^\s]*", "", text)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return md5(normalized.encode()).hexdigest()[:12]


def _dedup(items: list) -> list:
    """Remove duplicate messages, preserving first occurrence."""
    seen = set()
    out = []
    for item in items:
        text = json.dumps(item, default=str) if isinstance(item, dict) else str(item)
        fp = _fingerprint(text)
        if fp not in seen:
            seen.add(fp)
            out.append(item)
    return out


def _extract_text(item) -> str:
    """Get searchable text from an evidence item."""
    if isinstance(item, dict):
        return json.dumps(item, default=str)
    return str(item)


def compress_evidence_for_llm(state: dict, max_chars: int = 12000) -> dict:
    """
    Priority-compress evidence from state before LLM calls.

    Returns dict with:
      - compressed_evidence: str (ready for LLM)
      - dropped_count: int
      - kept_count: int
      - compression_reason: str
    """
    timeline = list(state.get("timeline", []) or [])
    ranked_evidence = list(state.get("ranked_evidence", []) or [])

    # Collect all evidence items for scoring
    all_items = []

    for item in timeline:
        all_items.append(("timeline", item))
    for item in ranked_evidence:
        all_items.append(("ranked_evidence", item))

    # Deduplicate
    deduped_timeline = _dedup(timeline)
    deduped_ranked = _dedup(ranked_evidence)

    total_before = len(timeline) + len(ranked_evidence)
    total_after_dedup = len(deduped_timeline) + len(deduped_ranked)
    dedup_dropped = total_before - total_after_dedup

    # Score and sort
    scored_timeline = sorted(
        [(item, _score_item(_extract_text(item))) for item in deduped_timeline],
        key=lambda x: x[1], reverse=True,
    )
    scored_ranked = sorted(
        [(item, _score_item(_extract_text(item))) for item in deduped_ranked],
        key=lambda x: x[1], reverse=True,
    )

    # Apply limits
    kept_timeline = [item for item, _ in scored_timeline[:8]]
    kept_ranked = [item for item, _ in scored_ranked[:10]]

    limit_dropped = (len(scored_timeline) - len(kept_timeline)) + (len(scored_ranked) - len(kept_ranked))

    # Build compressed output preserving structure
    compressed = {
        "timeline": kept_timeline,
        "ranked_evidence": kept_ranked,
    }

    # Add other state evidence (summaries are already compact)
    for key in ("gcp_findings", "k8s_findings", "code_findings", "t0_context"):
        val = state.get(key)
        if val:
            compressed[key] = val

    result_str = json.dumps(compressed, default=str)

    # Final safety truncation
    truncated = False
    if len(result_str) > max_chars:
        result_str = result_str[:max_chars] + "...[truncated]"
        truncated = True

    kept_count = len(kept_timeline) + len(kept_ranked)
    dropped_count = dedup_dropped + limit_dropped

    logger.info(f"[EVIDENCE COMPRESSOR] kept={kept_count}, dropped={dropped_count}, truncated={truncated}")
    if kept_count > 0:
        logger.info(f"[EVIDENCE COMPRESSOR KEPT] timeline={len(kept_timeline)}, ranked={len(kept_ranked)}")
    if dropped_count > 0:
        logger.info(f"[EVIDENCE COMPRESSOR DROPPED] dedup={dedup_dropped}, limit={limit_dropped}")
    if truncated:
        logger.info(f"[EVIDENCE COMPRESSOR TRUNCATED] final chars={max_chars}")

    return {
        "compressed_evidence": result_str,
        "compressed_data": compressed,
        "dropped_count": dropped_count,
        "kept_count": kept_count,
        "compression_reason": "priority_signal_filter",
    }
