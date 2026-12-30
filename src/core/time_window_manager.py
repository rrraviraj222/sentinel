"""
Time Window Manager
====================
Single source of truth for all incident time window construction.

Modes:
- explicit_range:  user gave start + end  (e.g. "6pm-11pm on 11th May")
- point_in_time:   user gave single time  (e.g. "around 5pm")
- relative:        user gave duration     (e.g. "last 2h")
- default:         no time given          (last 30 minutes)

investigation_start/end add padding for precursor/aftermath detection.
For explicit ranges, padding is small (30min).
For relative/default, investigation == user window (no extra padding needed).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from src.common.logger import get_logger

logger = get_logger()

# ── Config ────────────────────────────────────────────────────────────────────

DEFAULT_RELATIVE_WINDOW_MINUTES = 30
DEFAULT_SYMPTOM_WINDOW_MINUTES = 120   # wider window when symptoms suggest ongoing issue
POINT_IN_TIME_MAX_MINUTES = 240      # cap for point-in-time to prevent day-wide scans
T0_PRECURSOR_PADDING_MINUTES = 30
T0_AFTERMATH_PADDING_MINUTES = 30

# Symptoms that suggest the issue has been ongoing — use wider default window
_ONGOING_SYMPTOM_KEYWORDS = {
    "restart", "restarts", "crash", "crashloop", "oom", "high",
    "slow", "latency", "degraded", "failing", "down", "unavailable",
    "memory", "cpu", "spike", "outage",
}

# ── Modes ─────────────────────────────────────────────────────────────────────

WINDOW_MODE_EXPLICIT_RANGE = "explicit_range"
WINDOW_MODE_POINT_IN_TIME  = "point_in_time"
WINDOW_MODE_RELATIVE       = "relative"
WINDOW_MODE_DEFAULT        = "default"


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class TimeWindow:
    user_start: datetime
    user_end: datetime
    investigation_start: datetime
    investigation_end: datetime
    mode: str
    source: str
    precursor_padding_minutes: int = 0
    aftermath_padding_minutes: int = 0

    def gcp_start(self) -> str:
        return self.investigation_start.strftime("%Y-%m-%dT%H:%M:%SZ")

    def gcp_end(self) -> str:
        return self.investigation_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    def duration_hours(self) -> float:
        return (self.user_end - self.user_start).total_seconds() / 3600


# ── Helpers ───────────────────────────────────────────────────────────────────

def _to_utc(dt: str) -> datetime:
    return datetime.fromisoformat(
        dt.strip().replace("Z", "+00:00")
    ).astimezone(timezone.utc)


def _safe_minutes(value: Optional[str]) -> int:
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
    return DEFAULT_RELATIVE_WINDOW_MINUTES


# ── Window chunking ──────────────────────────────────────────────────────────

def choose_chunk_minutes(total_minutes: int) -> int:
    """Return optimal chunk size for a given total window duration."""
    if total_minutes <= 120:
        return 30
    if total_minutes <= 360:
        return 45
    return 60


def split_time_window(
    start: datetime,
    end: datetime,
    chunk_minutes: int | None = None,
) -> list[tuple[datetime, datetime]]:
    """
    Split a time window into non-overlapping chunks.

    Example: 18:00-23:00 with 30m chunks ->
        [(18:00,18:30), (18:30,19:00), ..., (22:30,23:00)]
    """
    total_minutes = int((end - start).total_seconds() / 60)
    chunk = chunk_minutes or choose_chunk_minutes(total_minutes)
    chunk = min(chunk, 60)  # hard cap at 60 minutes

    chunks: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        chunk_end = min(cursor + timedelta(minutes=chunk), end)
        chunks.append((cursor, chunk_end))
        cursor = chunk_end
    return chunks


def split_window_iso(
    start_iso: str,
    end_iso: str,
    chunk_minutes: int | None = None,
) -> list[tuple[str, str]]:
    """Same as split_time_window but accepts/returns ISO strings."""
    start = _to_utc(start_iso)
    end   = _to_utc(end_iso)
    return [
        (s.strftime("%Y-%m-%dT%H:%M:%SZ"), e.strftime("%Y-%m-%dT%H:%M:%SZ"))
        for s, e in split_time_window(start, end, chunk_minutes)
    ]


# ── Main builder ──────────────────────────────────────────────────────────────

def _clamp_future(dt: datetime, now: datetime) -> tuple[datetime, bool]:
    """Clamp a datetime to now if it's in the future. Returns (clamped_dt, was_clamped)."""
    if dt > now:
        return now, True
    return dt, False


def build_user_window(
    incident_time: Optional[str],
    incident_end_time: Optional[str],
    time_range: Optional[str],
    raw_query: Optional[str] = None,
) -> TimeWindow:
    """
    Build a TimeWindow from parsed input fields.

    Priority:
    1. explicit_range  — both incident_time and incident_end_time present
    2. point_in_time   — only incident_time present
    3. relative        — only time_range present
    4. default         — nothing present, use last 30 minutes

    Future dates are clamped to now to prevent querying non-existent data.
    """
    now = datetime.now(timezone.utc)

    # ── 1. Explicit range ─────────────────────────────────────────────────────
    if incident_time and incident_end_time:
        try:
            user_start = _to_utc(incident_time)
            user_end   = _to_utc(incident_end_time)
            # Clamp future dates
            user_start, start_clamped = _clamp_future(user_start, now)
            user_end, end_clamped = _clamp_future(user_end, now)
            if start_clamped or end_clamped:
                logger.warning(
                    f"[time_window] FUTURE DATE CLAMPED: incident_time={incident_time} "
                    f"incident_end_time={incident_end_time} -> clamped to now={now.isoformat()}"
                )
            # If both got clamped to same point, create a 30m window ending now
            if user_start >= user_end:
                user_start = now - timedelta(minutes=DEFAULT_RELATIVE_WINDOW_MINUTES)
                user_end = now
            return TimeWindow(
                user_start=user_start,
                user_end=user_end,
                investigation_start=user_start - timedelta(minutes=T0_PRECURSOR_PADDING_MINUTES),
                investigation_end=user_end + timedelta(minutes=T0_AFTERMATH_PADDING_MINUTES),
                mode=WINDOW_MODE_EXPLICIT_RANGE,
                source="user_explicit",
                precursor_padding_minutes=T0_PRECURSOR_PADDING_MINUTES,
                aftermath_padding_minutes=T0_AFTERMATH_PADDING_MINUTES,
            )
        except Exception:
            pass  # fall through to point_in_time

    # ── 2. Point in time ──────────────────────────────────────────────────────
    if incident_time:
        try:
            anchor = _to_utc(incident_time)
            # Clamp future dates
            anchor, was_clamped = _clamp_future(anchor, now)
            if was_clamped:
                logger.warning(
                    f"[time_window] FUTURE DATE CLAMPED: incident_time={incident_time} "
                    f"-> clamped to now={now.isoformat()}"
                )
            duration = min(_safe_minutes(time_range), POINT_IN_TIME_MAX_MINUTES)
            user_start = anchor
            user_end   = min(anchor + timedelta(minutes=duration), now)
            # If clamped to same point, create a window ending now
            if user_start >= user_end:
                user_start = now - timedelta(minutes=DEFAULT_RELATIVE_WINDOW_MINUTES)
                user_end = now
            return TimeWindow(
                user_start=user_start,
                user_end=user_end,
                investigation_start=user_start - timedelta(minutes=T0_PRECURSOR_PADDING_MINUTES),
                investigation_end=min(user_end + timedelta(minutes=T0_AFTERMATH_PADDING_MINUTES), now),
                mode=WINDOW_MODE_POINT_IN_TIME,
                source="point_in_time",
                precursor_padding_minutes=T0_PRECURSOR_PADDING_MINUTES,
                aftermath_padding_minutes=T0_AFTERMATH_PADDING_MINUTES,
            )
        except Exception:
            pass  # fall through to relative

    # ── 3. Relative window ────────────────────────────────────────────────────
    if time_range:
        minutes = _safe_minutes(time_range)
        now = datetime.now(timezone.utc)
        user_start = now - timedelta(minutes=minutes)
        return TimeWindow(
            user_start=user_start,
            user_end=now,
            investigation_start=user_start,
            investigation_end=now,
            mode=WINDOW_MODE_RELATIVE,
            source="relative",
        )

    # ── 4. Default ────────────────────────────────────────────────────────────
    now = datetime.now(timezone.utc)
    # Widen default window if query mentions ongoing symptoms
    default_minutes = DEFAULT_RELATIVE_WINDOW_MINUTES
    if raw_query:
        q = raw_query.lower()
        if any(kw in q for kw in _ONGOING_SYMPTOM_KEYWORDS):
            default_minutes = DEFAULT_SYMPTOM_WINDOW_MINUTES
    user_start = now - timedelta(minutes=default_minutes)
    return TimeWindow(
        user_start=user_start,
        user_end=now,
        investigation_start=user_start,
        investigation_end=now,
        mode=WINDOW_MODE_DEFAULT,
        source="default",
    )
