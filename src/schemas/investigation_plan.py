"""
Investigation Plan Schema
==========================
Output contract for the investigation planner.

The planner decides WHAT to investigate and in WHAT ORDER.
Agents execute the actual tool calls.
"""
from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class InvestigationStep(BaseModel):
    """One planned investigation step."""
    step_id:         int
    agent:           Literal["k8s", "gcp", "code", "knowledge"]
    reason:          str = Field(default="", description="Why this agent is needed for this incident")
    expected_signal: str = Field(default="", description="What signal we expect to find")
    priority:        Literal["high", "medium", "low"] = "medium"
    skip_if:         str = Field(default="", description="Condition under which this step can be skipped")


class InvestigationPlan(BaseModel):
    """Complete investigation plan produced by the planner."""
    goal:             str = Field(default="", description="One-sentence investigation goal")
    reported_service: str = Field(default="")
    query_type:       str = Field(default="", description="deployment|oom|latency|error|unknown")
    steps:            list[InvestigationStep] = Field(default_factory=list)
    stop_conditions:  list[str] = Field(
        default_factory=list,
        description="Conditions under which investigation should stop early",
    )
    fallback_steps:   list[InvestigationStep] = Field(
        default_factory=list,
        description="Steps to run if primary steps yield no root cause",
    )
    planner_confidence: Literal["low", "medium", "high"] = "medium"
    planner_reason:     str = Field(default="", description="Why this plan was chosen")
