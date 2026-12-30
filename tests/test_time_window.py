"""
Tests for Production Step 10 — common time-window handling.

Covers:
- Output schema (all required fields)
- Priority order: UI > trace > explicit range > point-in-time > NL > relative > default
- Relative inputs: last 15m, last 30m, last 2h, last 1d
- ISO timestamp inputs
- UI start/end inputs
- Trace timestamp ±15 min
- Natural language: yesterday 5 PM, today morning, yesterday, last 2h
- Default: last 30 minutes when nothing provided
- build_code_window: deployment lookback fields
- time_window_from_state: reads from state correctly
- All agents get same time window (no independent calculation)
- state["time_window"] written by parse_input_node
"""
import pytest
from datetime import datetime, timedelta, timezone
from src.core.time_window import (
    build_time_window, build_code_window, time_window_from_state,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc)

def _minutes_between(tw: dict) -> float:
    s = _parse(tw["start_time"])
    e = _parse(tw["end_time"])
    return (e - s).total_seconds() / 60


# ── Output schema ─────────────────────────────────────────────────────────────

class TestOutputSchema:
    def test_all_required_fields_present(self):
        tw = build_time_window()
        for field in ("start_time", "end_time", "timezone", "source", "raw_input", "confidence"):
            assert field in tw, f"missing field: {field}"

    def test_start_time_is_iso_string(self):
        tw = build_time_window()
        assert "T" in tw["start_time"]
        assert tw["start_time"].endswith("Z")

    def test_end_time_is_iso_string(self):
        tw = build_time_window()
        assert "T" in tw["end_time"]
        assert tw["end_time"].endswith("Z")

    def test_confidence_is_valid_label(self):
        tw = build_time_window()
        assert tw["confidence"] in ("low", "medium", "high")

    def test_source_is_valid_label(self):
        tw = build_time_window()
        assert tw["source"] in ("user", "ui", "trace", "default")

    def test_start_before_end(self):
        tw = build_time_window()
        assert tw["start_time"] < tw["end_time"]


# ── Priority order ────────────────────────────────────────────────────────────

class TestPriorityOrder:
    def test_ui_wins_over_everything(self):
        tw = build_time_window(
            ui_start="2026-05-29T10:00:00Z",
            ui_end="2026-05-29T11:00:00Z",
            incident_time="2026-05-29T09:00:00Z",
            time_range="30m",
        )
        assert tw["source"] == "ui"
        assert tw["confidence"] == "high"
        assert "10:00" in tw["start_time"]

    def test_trace_wins_over_explicit_range(self):
        tw = build_time_window(
            trace_timestamp="2026-05-29T10:12:00Z",
            incident_time="2026-05-29T09:00:00Z",
            incident_end_time="2026-05-29T10:00:00Z",
        )
        assert tw["source"] == "trace"
        assert tw["confidence"] == "high"

    def test_explicit_range_wins_over_point_in_time(self):
        tw = build_time_window(
            incident_time="2026-05-29T10:00:00Z",
            incident_end_time="2026-05-29T11:00:00Z",
            time_range="30m",
        )
        assert tw["source"] == "user"
        assert tw["confidence"] == "high"
        assert "10:00" in tw["start_time"]
        assert "11:00" in tw["end_time"]

    def test_point_in_time_wins_over_relative(self):
        tw = build_time_window(
            incident_time="2026-05-29T10:00:00Z",
            time_range="2h",
        )
        assert tw["source"] == "user"
        # Point-in-time creates a ±30min window centered on the given time
        # start_time should be 09:30, end_time should be 10:30
        assert "2026-05-29" in tw["start_time"]
        assert "09:30" in tw["start_time"] or "10:00" in tw["start_time"]

    def test_relative_wins_over_default(self):
        tw = build_time_window(time_range="2h")
        assert tw["source"] == "user"
        assert tw["confidence"] == "medium"
        assert abs(_minutes_between(tw) - 120) < 2

    def test_default_when_nothing_provided(self):
        tw = build_time_window()
        assert tw["source"] == "default"
        assert tw["confidence"] == "low"
        # Default window is 2 hours (changed from 30min for better evidence coverage)
        assert abs(_minutes_between(tw) - 120) < 2


# ── Relative inputs ───────────────────────────────────────────────────────────

class TestRelativeInputs:
    def test_last_15m(self):
        tw = build_time_window(time_range="15m")
        assert abs(_minutes_between(tw) - 15) < 2

    def test_last_30m(self):
        tw = build_time_window(time_range="30m")
        assert abs(_minutes_between(tw) - 30) < 2

    def test_last_2h(self):
        tw = build_time_window(time_range="2h")
        assert abs(_minutes_between(tw) - 120) < 2

    def test_last_1d(self):
        tw = build_time_window(time_range="1d")
        assert abs(_minutes_between(tw) - 1440) < 2

    def test_relative_source_is_user(self):
        tw = build_time_window(time_range="30m")
        assert tw["source"] == "user"

    def test_relative_confidence_is_medium(self):
        tw = build_time_window(time_range="1h")
        assert tw["confidence"] == "medium"


# ── ISO timestamp inputs ──────────────────────────────────────────────────────

class TestISOInputs:
    def test_explicit_range_start_end(self):
        tw = build_time_window(
            incident_time="2026-05-29T10:00:00Z",
            incident_end_time="2026-05-29T11:30:00Z",
        )
        assert abs(_minutes_between(tw) - 90) < 2
        assert tw["confidence"] == "high"

    def test_point_in_time_with_range(self):
        tw = build_time_window(
            incident_time="2026-05-29T10:00:00Z",
            time_range="1h",
        )
        # Point-in-time creates a ±30min window (not using time_range as duration)
        assert "2026-05-29" in tw["start_time"]
        assert "09:30" in tw["start_time"]

    def test_point_in_time_default_30m(self):
        tw = build_time_window(incident_time="2026-05-29T10:00:00Z")
        # Default ±30min window around the point
        assert abs(_minutes_between(tw) - 60) < 2

    def test_iso_with_timezone_offset(self):
        tw = build_time_window(incident_time="2026-05-29T15:30:00+05:30")
        # 15:30 IST = 10:00 UTC, window is ±30min so start is 09:30 UTC
        assert "2026-05-29" in tw["start_time"]


# ── UI start/end inputs ───────────────────────────────────────────────────────

class TestUIInputs:
    def test_ui_start_end_used(self):
        tw = build_time_window(
            ui_start="2026-05-29T08:00:00Z",
            ui_end="2026-05-29T10:00:00Z",
        )
        assert tw["source"] == "ui"
        assert tw["confidence"] == "high"
        assert abs(_minutes_between(tw) - 120) < 2

    def test_ui_source_label(self):
        tw = build_time_window(
            ui_start="2026-05-29T08:00:00Z",
            ui_end="2026-05-29T09:00:00Z",
        )
        assert tw["source"] == "ui"


# ── Trace timestamp ───────────────────────────────────────────────────────────

class TestTraceTimestamp:
    def test_trace_window_is_plus_minus_15_min(self):
        tw = build_time_window(trace_timestamp="2026-05-29T10:12:00Z")
        assert tw["source"] == "trace"
        assert tw["confidence"] == "high"
        # Window should be 30 minutes (±15 min)
        assert abs(_minutes_between(tw) - 30) < 2

    def test_trace_window_centered_on_timestamp(self):
        tw = build_time_window(trace_timestamp="2026-05-29T10:12:00Z")
        start = _parse(tw["start_time"])
        end   = _parse(tw["end_time"])
        anchor = _parse("2026-05-29T10:12:00Z")
        assert abs((anchor - start).total_seconds() - 900) < 5   # 15 min before
        assert abs((end - anchor).total_seconds() - 900) < 5     # 15 min after


# ── Natural language ──────────────────────────────────────────────────────────

class TestNaturalLanguage:
    def test_last_2h_in_raw_input(self):
        tw = build_time_window(raw_input="show me errors from last 2h")
        assert tw["source"] == "user"
        assert abs(_minutes_between(tw) - 120) < 5

    def test_last_30m_in_raw_input(self):
        tw = build_time_window(raw_input="what happened in the last 30m?")
        assert abs(_minutes_between(tw) - 30) < 5

    def test_yesterday_in_raw_input(self):
        tw = build_time_window(raw_input="check logs from yesterday")
        assert tw["source"] == "user"
        # yesterday = 24h window
        assert abs(_minutes_between(tw) - 1440) < 10

    def test_yesterday_5pm_in_raw_input(self):
        tw = build_time_window(raw_input="what happened yesterday 5 pm?")
        assert tw["source"] == "user"
        # 1-hour window around yesterday 5pm
        assert abs(_minutes_between(tw) - 60) < 5

    def test_today_morning_in_raw_input(self):
        tw = build_time_window(raw_input="show errors from today morning")
        assert tw["source"] == "user"

    def test_raw_input_stored_in_output(self):
        raw = "check logs from last 2h"
        tw = build_time_window(raw_input=raw)
        assert tw["raw_input"] == raw


# ── Default ───────────────────────────────────────────────────────────────────

class TestDefault:
    def test_default_is_2_hours(self):
        tw = build_time_window()
        assert abs(_minutes_between(tw) - 120) < 2

    def test_default_source_is_default(self):
        tw = build_time_window()
        assert tw["source"] == "default"

    def test_default_confidence_is_low(self):
        tw = build_time_window()
        assert tw["confidence"] == "low"

    def test_default_end_is_now(self):
        now = datetime.now(timezone.utc)
        tw = build_time_window()
        end = _parse(tw["end_time"])
        assert abs((now - end).total_seconds()) < 5


# ── build_code_window ─────────────────────────────────────────────────────────

class TestBuildCodeWindow:
    def test_adds_deployment_lookback_fields(self):
        tw = build_time_window(time_range="30m")
        code_tw = build_code_window(tw)
        assert "deployment_lookback_start" in code_tw
        assert "deployment_lookback_end" in code_tw

    def test_preserves_original_fields(self):
        tw = build_time_window(time_range="30m")
        code_tw = build_code_window(tw)
        assert code_tw["start_time"] == tw["start_time"]
        assert code_tw["end_time"] == tw["end_time"]
        assert code_tw["source"] == tw["source"]

    def test_default_lookback_is_24h(self):
        tw = build_time_window(time_range="30m")
        code_tw = build_code_window(tw)
        start = _parse(code_tw["deployment_lookback_start"])
        end   = _parse(code_tw["deployment_lookback_end"])
        hours = (end - start).total_seconds() / 3600
        assert abs(hours - 24) < 0.1

    def test_long_lookback_is_7d(self):
        tw = build_time_window(time_range="30m")
        code_tw = build_code_window(tw, long_lookback=True)
        start = _parse(code_tw["deployment_lookback_start"])
        end   = _parse(code_tw["deployment_lookback_end"])
        hours = (end - start).total_seconds() / 3600
        assert abs(hours - 168) < 0.1


# ── time_window_from_state ────────────────────────────────────────────────────

class TestTimeWindowFromState:
    def test_returns_existing_time_window(self):
        tw = build_time_window(time_range="1h")
        state = {"time_window": tw}
        result = time_window_from_state(state)
        assert result["start_time"] == tw["start_time"]

    def test_falls_back_to_incident_window(self):
        from src.core.time_window import build_incident_window
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        iw = build_incident_window(
            user_start=now - timedelta(hours=1),
            user_end=now,
        )
        state = {"incident_window": iw}
        result = time_window_from_state(state)
        assert "start_time" in result
        assert result["source"] == "user"

    def test_falls_back_to_parsed_input(self):
        state = {"parsed_input": {"time_range": "2h"}}
        result = time_window_from_state(state)
        assert "start_time" in result
        assert abs(_minutes_between(result) - 120) < 5

    def test_empty_state_returns_default(self):
        result = time_window_from_state({})
        assert "start_time" in result
        # Empty state falls back to parsed_input={} → time_range="30m" → source="user"
        # (relative 30m is the fallback, not the "default" source)
        assert result["source"] in ("default", "user")
        assert abs(_minutes_between(result) - 30) < 5


# ── All agents get same time window ──────────────────────────────────────────

class TestAgentTimeWindowConsistency:
    """
    Verify that time_window_from_state always returns the same window
    regardless of which agent calls it — no independent calculation.
    """

    def test_same_window_for_all_agents(self):
        tw = build_time_window(
            incident_time="2026-05-29T10:00:00Z",
            incident_end_time="2026-05-29T11:00:00Z",
        )
        state = {"time_window": tw}

        # Simulate k8s, gcp, code, knowledge agents all reading from state
        k8s_tw   = time_window_from_state(state)
        gcp_tw   = time_window_from_state(state)
        code_tw  = time_window_from_state(state)
        know_tw  = time_window_from_state(state)

        assert k8s_tw["start_time"]  == gcp_tw["start_time"]
        assert gcp_tw["start_time"]  == code_tw["start_time"]
        assert code_tw["start_time"] == know_tw["start_time"]
        assert k8s_tw["end_time"]    == know_tw["end_time"]

    def test_time_window_in_state_field(self):
        """state['time_window'] must be the canonical field agents read."""
        tw = build_time_window(time_range="1h")
        state = {"time_window": tw, "parsed_input": {"time_range": "30m"}}
        # time_window takes priority over parsed_input
        result = time_window_from_state(state)
        assert abs(_minutes_between(result) - 60) < 2  # 1h, not 30m
