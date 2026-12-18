"""The message shapes every agent uses (see docs/architecture.md, section 5)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from engine.llm import Usage

AgentName = Literal["content", "research", "seo", "competitor", "crm"]


class Task(BaseModel):
    task_id: str
    agent: AgentName
    goal: str
    context: dict[str, Any] = Field(default_factory=dict)
    constraints: list[str] = Field(default_factory=list)
    output_schema: str = "text"


class Result(BaseModel):
    task_id: str
    agent: AgentName
    status: Literal["ok", "needs_input", "failed"]
    output: dict[str, Any]
    open_questions: list[str] = Field(default_factory=list)
    usages: list[Usage] = Field(default_factory=list)  # every model call this step made


# --- the router's structured output ---
class PlanStep(BaseModel):
    agent: AgentName
    goal: str = Field(description="What this agent must produce, in one sentence")
    constraints: list[str] = Field(description="e.g. platform, length; empty if none")


class RoutePlan(BaseModel):
    kind: Literal["answer", "route", "clarify"] = Field(
        description="answer: a question about the brand itself; route: work for specialist "
        "agents; clarify: too unclear to act on"
    )
    steps: list[PlanStep] = Field(description="In order. Empty unless kind is route")
    clarifying_question: str = Field(description="Only when kind is clarify, else empty")
    reasoning: str = Field(description="One sentence on why")
