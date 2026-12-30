from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from src.common.logger import get_logger

logger = get_logger()


@dataclass
class IncidentWindow:
    user_start: datetime
    user_end: datetime
    investigation_start: datetime
    investigation_end: datetime
    lookback_hours: int = 2
    cooldown_minutes: int = 30

    def gcp_start(self) -> str:
        return self.investigation_start.strftime("%Y-%m-%dT%H:%M:%SZ")

    def gcp_end(self) -> str:
        return self.investigation_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    def duration_hours(self) -> float:
        return (self.user_end - self.user_start).total_seconds() / 3600


def build_incident_window(
    user_start: datetime,
    user_end: datetime,
    lookback_hours: int = 2,
    cooldown_minutes: int = 30,
) -> IncidentWindow:
    return IncidentWindow(
        user_start=user_start,
        user_end=user_end,
        investigation_start=user_start - timedelta(hours=lookback_hours),
        investigation_end=user_end + timedelta(minutes=cooldown_minutes),
        lookback_hours=lookback_hours,
        cooldown_minutes=cooldown_minutes,
    )


def parse_incident_window(incident_time: str, time_range: str = "30m") -> IncidentWindow:
    """
    Build an IncidentWindow from parsed state fields.

    - If incident_time contains a range (start + end already resolved upstream), use it.
    - Otherwise center a window around incident_time using time_range as duration.
    - Falls back to a 30-minute window ending now if nothing is parseable.
    - Future dates are clamped to now.
    """
    now = datetime.now(timezone.utc)

    if incident_time:
        try:
            ts = incident_time.strip().replace("Z", "+00:00")
            center = datetime.fromisoformat(ts).astimezone(timezone.utc)
            # Clamp future dates
            if center > now:
                logger.warning(f"[parse_incident_window] FUTURE DATE CLAMPED: {incident_time} -> now")
                center = now
            minutes = _to_minutes(time_range)
            user_start = center
            user_end = min(center + timedelta(minutes=minutes), now)
            if user_start >= user_end:
                user_start = now - timedelta(minutes=minutes)
                user_end = now
            return build_incident_window(user_start, user_end)
        except Exception:
            pass

    # fallback — recent window
    minutes = _to_minutes(time_range)
    return build_incident_window(
        user_start=now - timedelta(minutes=minutes),
        user_end=now,
    )


def _to_minutes(value: str) -> int:
    value = (value or "30m").strip().lower()
    try:
        if value.endswith("m"):
            return int(value[:-1])
        if value.endswith("h"):
            return int(value[:-1]) * 60
        if value.endswith("d"):
            return int(value[:-1]) * 24 * 60
    except Exception:
        pass
    return 30


# ============================================================
# Unified TimeWindow dict (TODO Step 10 output schema)
# ============================================================
# All agents read state["time_window"] — never compute their own.
#
# Schema:
# {
#   "start_time":  str (ISO-8601 UTC),
#   "end_time":    str (ISO-8601 UTC),
#   "timezone":    str (IANA tz name, default UTC),
#   "source":      "user" | "ui" | "trace" | "default",
#   "raw_input":   str (original user string),
#   "confidence":  "low" | "medium" | "high",
#   # Extended fields for code/deployment lookback
#   "deployment_lookback_start": str (ISO-8601 UTC),
#   "deployment_lookback_end":   str (ISO-8601 UTC),
# }

_DEFAULT_TZ = "UTC"
_DEFAULT_MINUTES = 120  # 2 hours for better incident context
_DEPLOYMENT_LOOKBACK_HOURS = 24   # default deployment lookback
_DEPLOYMENT_LOOKBACK_LONG_HOURS = 168  # 7 days for broader code search

# Natural-language patterns → (anchor_offset_hours, duration_minutes)
# anchor_offset_hours: hours before now to place the start
_NL_PATTERNS: list[tuple[list[str], int, int]] = [
    (["last 15m", "last 15 min", "last 15 minutes"],          0,   15),
    (["last 30m", "last 30 min", "last 30 minutes"],          0,   30),
    (["last 1h",  "last 1 hour", "last one hour"],            0,   60),
    (["last 2h",  "last 2 hours", "last two hours"],          0,  120),
    (["last 3h",  "last 3 hours"],                            0,  180),
    (["last 6h",  "last 6 hours"],                            0,  360),
    (["last 12h", "last 12 hours"],                           0,  720),
    (["last 1d",  "last 1 day",  "last 24h", "last 24 hours"], 0, 1440),
    (["last 7d",  "last 7 days", "last week"],                0, 10080),
    (["yesterday morning"],                                  36,  240),
    (["yesterday afternoon"],                                28,  240),
    (["yesterday evening"],                                  20,  240),
    (["yesterday 5 pm", "yesterday 5pm", "yesterday 17:00"],  19,   60),
    (["yesterday 6 pm", "yesterday 6pm", "yesterday 18:00"],  18,   60),
    (["yesterday"],                                          24, 1440),
    (["today morning", "this morning"],                       12,  240),
    (["today afternoon", "this afternoon"],                    6,  240),
    (["today evening", "this evening"],                        2,  240),
]


def build_time_window(
    raw_input: str = "",
    incident_time: str = "",
    incident_end_time: str = "",
    time_range: str = "",
    ui_start: str = "",
    ui_end: str = "",
    trace_timestamp: str = "",
    tz_name: str = _DEFAULT_TZ,
) -> dict:
    """
    Build the unified time_window dict consumed by all agents.

    Priority order:
    1. UI-selected start/end  (ui_start + ui_end)  → source="ui",    confidence="high"
    2. Trace timestamp ±15 min (trace_timestamp)    → source="trace",  confidence="high"
    3. Explicit ISO range     (incident_time + end) → source="user",  confidence="high"
    4. ISO point-in-time ±30 min (incident_time only) → source="user",  confidence="medium"
    5. Natural-language       (raw_input patterns)  → source="user",  confidence="medium"
    6. Relative shorthand     (time_range: 30m/2h)  → source="user",  confidence="medium"
    7. Default                (last 2 hours)        → source="default",confidence="low"
    """
    now = datetime.now(timezone.utc)

    # 1. UI-selected window
    if ui_start and ui_end:
        start, end = _parse_iso(ui_start), _parse_iso(ui_end)
        if start and end:
            result = _make(start, end, "ui", raw_input, tz_name, "high")
            logger.info(f"[TIME] Case 1 (UI picker): {result['start_time']} -> {result['end_time']} | confidence={result['confidence']} | source={result['source']}")
            return result

    # 2. Trace timestamp ±15 min
    if trace_timestamp:
        anchor = _parse_iso(trace_timestamp)
        if anchor:
            start = anchor - timedelta(minutes=15)
            end   = anchor + timedelta(minutes=15)
            result = _make(start, end, "trace", raw_input, tz_name, "high")
            logger.info(f"[TIME] Case 2 (Trace ±15min): {result['start_time']} -> {result['end_time']} | confidence={result['confidence']} | source={result['source']} | anchor={trace_timestamp}")
            return result

    # 3. Explicit ISO range
    if incident_time and incident_end_time:
        start, end = _parse_iso(incident_time), _parse_iso(incident_end_time)
        if start and end:
            # Clamp future dates to now
            if start > now:
                logger.warning(f"[TIME] FUTURE DATE CLAMPED: start={start.isoformat()} -> now")
                start = now - timedelta(minutes=_DEFAULT_MINUTES)
            if end > now:
                logger.warning(f"[TIME] FUTURE DATE CLAMPED: end={end.isoformat()} -> now")
                end = now
            result = _make(start, end, "user", raw_input, tz_name, "high")
            logger.info(f"[TIME] Case 3 (Explicit range): {result['start_time']} -> {result['end_time']} | confidence={result['confidence']} | source={result['source']}")
            return result

    # 4. ISO point-in-time (center ±30 min around timestamp)
    if incident_time:
        anchor = _parse_iso(incident_time)
        if anchor:
            # Clamp future dates to now
            if anchor > now:
                logger.warning(f"[TIME] FUTURE DATE CLAMPED: anchor={anchor.isoformat()} -> now")
                anchor = now
            start = anchor - timedelta(minutes=30)
            end   = min(anchor + timedelta(minutes=30), now)
            result = _make(start, end, "user", raw_input, tz_name, "medium")
            logger.info(f"[TIME] Case 4 (ISO ±30min): {result['start_time']} -> {result['end_time']} | confidence={result['confidence']} | source={result['source']} | input={incident_time}")
            return result

    # 5. Natural-language patterns in raw_input
    if raw_input:
        nl = _parse_natural_language(raw_input, now)
        if nl:
            result = _make(nl[0], nl[1], "user", raw_input, tz_name, "medium")
            logger.info(f"[TIME] Case 5 (Natural language): {result['start_time']} -> {result['end_time']} | confidence={result['confidence']} | source={result['source']} | input={raw_input}")
            return result

    # 6. Relative shorthand (e.g. "30m", "2h", "1d")
    if time_range:
        minutes = _to_minutes(time_range)
        if minutes > 0:
            start = now - timedelta(minutes=minutes)
            result = _make(start, now, "user", raw_input, tz_name, "medium")
            logger.info(f"[TIME] Case 6 (Relative shorthand): {result['start_time']} -> {result['end_time']} | confidence={result['confidence']} | source={result['source']} | range={time_range}")
            return result

    # 7. Default: last 2 hours
    start = now - timedelta(minutes=_DEFAULT_MINUTES)
    result = _make(start, now, "default", raw_input, tz_name, "low")
    logger.info(f"[TIME] Case 7 (Default 2h): {result['start_time']} -> {result['end_time']} | confidence={result['confidence']} | source={result['source']}")
    return result


def build_code_window(time_window: dict, long_lookback: bool = False) -> dict:
    """
    Build the deployment/code lookback window for the code agent.

    Rule (from TODO spec):
    - incident window = time_window start/end
    - deployment lookback = last 24h (or 7d for long_lookback)

    Returns a copy of time_window with deployment_lookback_start/end added.
    """
    now = datetime.now(timezone.utc)
    hours = _DEPLOYMENT_LOOKBACK_LONG_HOURS if long_lookback else _DEPLOYMENT_LOOKBACK_HOURS
    lookback_start = now - timedelta(hours=hours)

    result = dict(time_window)
    result["deployment_lookback_start"] = _iso(lookback_start)
    result["deployment_lookback_end"]   = _iso(now)
    return result


def time_window_from_state(state: dict) -> dict:
    """
    Extract or build the time_window dict from graph state.
    Agents call this to get the shared time window.
    Returns the canonical time_window dict.
    """
    # Prefer already-computed time_window
    tw = state.get("time_window")
    if tw and tw.get("start_time") and tw.get("end_time"):
        return tw

    # Fall back to incident_window (IncidentWindow dataclass)
    iw = state.get("incident_window")
    if iw and hasattr(iw, "gcp_start"):
        return _make(
            iw.investigation_start,
            iw.investigation_end,
            source="user",
            raw_input="",
            tz_name=_DEFAULT_TZ,
            confidence="medium",
        )

    # Fall back to parsed_input fields
    parsed = state.get("parsed_input") or {}
    return build_time_window(
        incident_time=parsed.get("incident_time") or "",
        incident_end_time=parsed.get("incident_end_time") or "",
        time_range=parsed.get("time_range") or "30m",
        raw_input=state.get("raw_input") or "",
    )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make(
    start: datetime,
    end: datetime,
    source: str,
    raw_input: str,
    tz_name: str,
    confidence: str,
) -> dict:
    """Build the canonical time_window dict."""
    return {
        "start_time":  _iso(start),
        "end_time":    _iso(end),
        "timezone":    tz_name or _DEFAULT_TZ,
        "source":      source,
        "raw_input":   raw_input or "",
        "confidence":  confidence,
    }


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(
            value.strip().replace("Z", "+00:00")
        ).astimezone(timezone.utc)
    except Exception:
        return None


def _parse_natural_language(
    raw: str,
    now: datetime,
) -> Optional[tuple[datetime, datetime]]:
    """
    Match natural-language time expressions in raw input.
    Returns (start, end) or None.
    """
    lower = raw.lower()
    for patterns, offset_hours, duration_minutes in _NL_PATTERNS:
        for pattern in patterns:
            if pattern in lower:
                anchor = now - timedelta(hours=offset_hours)
                # Floor to the hour for cleaner windows
                anchor = anchor.replace(minute=0, second=0, microsecond=0)
                end = anchor + timedelta(minutes=duration_minutes)
                return anchor, end
    return None


def time_range_to_minutes(value: str) -> int:
    """Convert time range string (e.g. '30m', '2h', '1d') to minutes."""
    value = (value or "30m").strip().lower()
    try:
        if value.endswith("m"):
            return int(value[:-1])
        if value.endswith("h"):
            return int(value[:-1]) * 60
        if value.endswith("d"):
            return int(value[:-1]) * 24 * 60
    except Exception:
        return 30
    return 30


def resolve_time_window(incident_time: str, time_range: str = "30m") -> tuple[str, str]:
    """Resolve incident_time + time_range into (start_iso, end_iso) for GMP queries.

    If incident_time is provided, centers the window around it.
    If not, uses now - time_range → now.
    Future dates are clamped to now.
    """
    now = datetime.now(timezone.utc)
    minutes = time_range_to_minutes(time_range)
    half = minutes // 2

    if incident_time:
        try:
            ts = incident_time.strip().replace("Z", "+00:00")
            center = datetime.fromisoformat(ts)
            # Clamp future dates
            if center > now:
                logger.warning(f"[resolve_time_window] FUTURE DATE CLAMPED: {incident_time} -> now")
                center = now
            start = center - timedelta(minutes=half)
            end = min(center + timedelta(minutes=half), now)
        except Exception:
            start = now - timedelta(minutes=minutes)
            end = now
    else:
        start = now - timedelta(minutes=minutes)
        end = now

    return start.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_incident_age_minutes(time_window: dict | None) -> int | None:
    """Parse incident age from time_window.
    
    Args:
        time_window: Dict with 'start_time' key containing ISO 8601 timestamp (may end in Z)
    
    Returns:
        Age in minutes if valid timestamp, None if invalid/missing
    """
    if not time_window:
        return None
    
    start = time_window.get("start_time") or ""
    if not start:
        return None
    
    try:
        if start.endswith("Z"):
            start = start.replace("Z", "+00:00")
        
        start_dt = datetime.fromisoformat(start)
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=timezone.utc)
        
        now = datetime.now(timezone.utc)
        return int((now - start_dt).total_seconds() / 60)
    except Exception:
        return None
