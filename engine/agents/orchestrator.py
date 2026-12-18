"""Agent Zero's full loop: understand -> plan -> route -> combine -> brand check -> reply.

The owner only ever talks to this object. Specialists, the router and the brand check are
all called from here, so there is one place that sees everything.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from engine.agents.agent_zero import AgentZero
from engine.agents.brand_check import BrandChecker, BrandCheckResult
from engine.agents.specialists import CLIENT_FACING, Agent, get_agents
from engine.contracts import AgentName, Result, RoutePlan, Task
from engine.llm import Usage


@dataclass
class Reply:
    kind: str
    text: str
    plan: RoutePlan | None = None
    results: list[Result] = field(default_factory=list)
    checks: dict[str, BrandCheckResult] = field(default_factory=dict)
    usages: list[Usage] = field(default_factory=list)


@dataclass
class Orchestrator:
    answerer: AgentZero
    router: object  # LLMRouter or KeywordRouter: anything with .plan(request) -> RoutePlan
    checker: BrandChecker
    agents: dict[AgentName, Agent] = field(default_factory=get_agents)
    llm_brand_check: bool = False  # off while specialists are stubs: no point paying to judge
    max_revisions: int = 1

    def handle(self, request: str) -> Reply:
        plan = self.router.plan(request)
        usages = [self.router.last.usage] if getattr(self.router, "last", None) else []

        if plan.kind == "clarify":
            return Reply("clarify", plan.clarifying_question, plan, usages=usages)

        if plan.kind == "answer" or not plan.steps:
            completion = self.answerer.ask(request)
            return Reply("answer", completion.text, plan, usages=[*usages, completion.usage])

        results: list[Result] = []
        checks: dict[str, BrandCheckResult] = {}
        previous: dict[str, dict] = {}
        for i, step in enumerate(plan.steps, start=1):
            task = Task(
                task_id=f"t{i}",
                agent=step.agent,
                goal=step.goal,
                # The chain: each agent sees the owner's request and earlier agents' outputs.
                context={"request": request, "previous_results": dict(previous)},
                constraints=step.constraints,
            )
            result = self.agents[step.agent].run(task)

            usages += result.usages
            if step.agent in CLIENT_FACING and result.output.get("brand_check", {}) is None:
                pass  # the agent produced nothing client-facing (e.g. no draft): nothing to check
            elif step.agent in CLIENT_FACING and "brand_check" in result.output:
                # The agent already checked (and revised) its own output: reuse that verdict.
                checks[task.task_id] = BrandCheckResult.model_validate(result.output["brand_check"])
            elif step.agent in CLIENT_FACING:
                check = self.checker.check(result.output.get("text", ""), self.llm_brand_check)
                for _ in range(self.max_revisions):
                    if check.passed:
                        break
                    # Send it back once with the reasons, as the architecture describes.
                    reasons = [f"{r.id} {r.name}: {r.reason}" for r in check.rules if not r.passed]
                    task.constraints = [*task.constraints, *(f"Fix: {x}" for x in reasons)]
                    result = self.agents[step.agent].run(task)
                    usages += result.usages
                    check = self.checker.check(result.output.get("text", ""), self.llm_brand_check)
                checks[task.task_id] = check
                if self.checker.last_usage and self.llm_brand_check:
                    usages.append(self.checker.last_usage)

            results.append(result)
            previous[f"{task.task_id}:{step.agent}"] = result.output

        return Reply("route", self._combine(results, checks), plan, results, checks, usages)

    @staticmethod
    def _combine(results: list[Result], checks: dict[str, BrandCheckResult]) -> str:
        lines = []
        for r in results:
            line = f"{r.agent}: {r.output.get('text', '')}"
            if r.task_id in checks:
                c = checks[r.task_id]
                line += f"\n  brand check: {'pass' if c.passed else 'FLAGGED'} ({c.score}/100)"
            lines.append(line)
        return "\n".join(lines)
