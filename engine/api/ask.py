"""POST /api/ask: one request through Agent Zero's orchestrator, as JSON for the panel.

The orchestrator (engine/agents/orchestrator.py) is used exactly as the CLI's `engine run`
uses it. Two things are added around it, not inside it:

- A fixed route. When the owner picks an agent on the panel, FixedRouter stands in for the
  LLM router. The orchestrator only needs "something with .plan(request)", so it can't
  tell the difference (duck typing), and its behaviour stays untouched.
- Translation. Reply is a dataclass full of engine objects (Usage, BrandCheckResult ...);
  to_response() flattens it into the AskOut shape the browser understands.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from engine.agents.brand_check import BrandCheckResult
from engine.agents.orchestrator import Reply
from engine.contracts import AgentName, PlanStep, RoutePlan
from engine.usage import cost_usd

Route = Literal["auto", "agent_zero", "content", "research", "seo", "competitor", "crm"]


class AskIn(BaseModel):
    brand: str
    message: str = Field(min_length=1, max_length=4000)
    route: Route = "auto"


class StepOut(BaseModel):
    agent: str
    goal: str
    constraints: list[str]


class PlanOut(BaseModel):
    reasoning: str
    steps: list[StepOut]


class CallOut(BaseModel):
    agent: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


class RuleOut(BaseModel):
    id: str
    text: str
    passed: bool
    note: str


class BrandCheckOut(BaseModel):
    score: int
    passed: bool
    rules: list[RuleOut]


class AskOut(BaseModel):
    kind: Literal["answer", "route", "clarify"]
    reply: str
    plan: PlanOut | None
    calls: list[CallOut]
    brand_check: BrandCheckOut | None
    total_cost_usd: float


class FixedRouter:
    """The owner chose the agent: no routing call, no routing cost."""

    last = None  # the orchestrator reads router.last.usage when a router made a model call

    def __init__(self, route: Route):
        self.route = route

    def plan(self, request: str) -> RoutePlan:
        if self.route == "agent_zero":
            return RoutePlan(
                kind="answer", steps=[], clarifying_question="", reasoning="You asked Agent Zero."
            )
        agent: AgentName = self.route  # type: ignore[assignment]
        return RoutePlan(
            kind="route",
            steps=[PlanStep(agent=agent, goal=request, constraints=[])],
            clarifying_question="",
            reasoning=f"You sent this straight to the {agent} agent.",
        )


def call_agents(reply: Reply) -> list[tuple[str, object]]:
    """Each model call with the agent that made it. Calls not made by a specialist (the
    router, the answer, the orchestrator's own brand check) belong to Agent Zero."""
    by_usage = {id(u): r.agent for r in reply.results for u in r.usages}
    return [(by_usage.get(id(u), "agent_zero"), u) for u in reply.usages]


def final_check(reply: Reply) -> BrandCheckResult | None:
    """The brand check of the last checked output: what the owner would actually send."""
    for result in reversed(reply.results):
        if result.task_id in reply.checks:
            return reply.checks[result.task_id]
    return None


def to_response(reply: Reply) -> AskOut:
    calls = [
        CallOut(
            agent=agent,
            provider=u.provider,
            model=u.model,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cost_usd=round(cost_usd(u), 6),
        )
        for agent, u in call_agents(reply)
    ]
    plan = None
    if reply.plan is not None:
        # Steps only run when the plan routes; for an answer or a question back, the
        # orchestrator ignores them, so showing them would describe work that never happened.
        steps = reply.plan.steps if reply.kind == "route" else []
        plan = PlanOut(
            reasoning=reply.plan.reasoning,
            steps=[StepOut(**s.model_dump()) for s in steps],
        )
    check = final_check(reply)
    return AskOut(
        kind=reply.kind,  # type: ignore[arg-type]
        reply=reply.text,
        plan=plan,
        calls=calls,
        brand_check=None
        if check is None
        else BrandCheckOut(
            score=check.score,
            passed=check.passed,
            rules=[
                RuleOut(id=r.id, text=r.name, passed=r.passed, note=r.reason) for r in check.rules
            ],
        ),
        total_cost_usd=round(sum(c.cost_usd for c in calls), 6),
    )
