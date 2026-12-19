"""Agent Zero as a real agent loop: specialists are tools, and the model decides each step.

The S1-09 router plans everything up front (one call, then a fixed list of steps). Here the
model adapts as it goes:

    call the model -> it asks for tools -> run them -> send ALL results back -> repeat

until it replies without asking for a tool, or the step limit is reached.

Two things stay in code rather than being left to the model:
- the step limit (max_steps), so a confused model can never loop for ever, and
- the brand check of client-facing output, which runs on every such result before the
  model even sees it. "Mandatory" means enforced, not requested in a prompt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from engine.agents.agent_zero import build_system_prompt
from engine.agents.brand_check import BrandChecker, BrandCheckResult
from engine.agents.specialists import CLIENT_FACING, SPECIALISTS, Agent, get_agents
from engine.brand import Brand
from engine.budget import LimitReached
from engine.contracts import AgentName, PlanStep, Result, RoutePlan, Task
from engine.llm import LLMProvider, Message, ToolCall, ToolResult, ToolSpec, Usage, add_usage
from engine.prompts import load_template
from engine.trace import Trace, short, usage_fields

ASK_OWNER = "ask_owner"


def tool_name(agent: str) -> str:
    return f"{agent}_agent"


def specialist_tool(agent: AgentName, description: str) -> ToolSpec:
    # A strict schema: every field required, nothing extra allowed. With strict mode on,
    # the API guarantees the model's tool input has exactly this shape.
    return ToolSpec(
        name=tool_name(agent),
        description=description,
        input_schema={
            "type": "object",
            "properties": {
                "goal": {
                    "type": "string",
                    "description": "What this agent must produce, in one sentence.",
                },
                "constraints": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Platform, length, audience and similar. Empty if none.",
                },
                "context": {
                    "type": "string",
                    "description": "Facts from the conversation or from earlier results that "
                    "this agent needs. Empty string if none.",
                },
            },
            "required": ["goal", "constraints", "context"],
            "additionalProperties": False,
        },
    )


ASK_OWNER_TOOL = ToolSpec(
    name=ASK_OWNER,
    description="Ask the owner one short clarifying question when the request is too unclear "
    "to act on. This ends your turn.",
    input_schema={
        "type": "object",
        "properties": {"question": {"type": "string"}},
        "required": ["question"],
        "additionalProperties": False,
    },
)

# Built once and kept in a fixed order: the tool list is part of the cached prompt prefix.
TOOLS: list[ToolSpec] = [specialist_tool(a, d) for a, d in SPECIALISTS.items()] + [ASK_OWNER_TOOL]
TOOL_TO_AGENT: dict[str, AgentName] = {tool_name(a): a for a in SPECIALISTS}


@dataclass
class LoopReply:
    kind: str  # "answer", "route", "clarify" or "limit"
    text: str
    calls: list[tuple[str, str]] = field(default_factory=list)  # (agent, goal), in order
    results: list[Result] = field(default_factory=list)
    checks: dict[str, BrandCheckResult] = field(default_factory=dict)
    steps: int = 0
    usages: list[Usage] = field(default_factory=list)
    run_id: str | None = None  # set when the run is traced (logs/runs/<run_id>.jsonl)


@dataclass
class AgentZeroLoop:
    brand: Brand
    provider: LLMProvider
    agents: dict[AgentName, Agent] = field(default_factory=get_agents)
    checker: BrandChecker | None = None
    llm_brand_check: bool = False  # for outputs that arrive without their own check (stubs)
    max_steps: int = 6
    trace_dir: Path | None = None  # e.g. logs/runs: one JSONL trace per request

    def __post_init__(self) -> None:
        self.system = load_template("agent_zero_loop").format(
            agent_zero=build_system_prompt(self.brand)
        )
        self.checker = self.checker or BrandChecker(self.brand, self.provider)
        self._trace: Trace | None = None

    def _log(self, event_type: str, **fields) -> None:
        if self._trace is not None:
            self._trace.write(event_type, **fields)

    # ---- running one tool ----
    def _run_tool(self, call: ToolCall, request: str, reply: LoopReply) -> ToolResult:
        agent = TOOL_TO_AGENT.get(call.name)
        if agent is None:
            return ToolResult(call.id, call.name, f"Unknown tool {call.name!r}.", is_error=True)
        task = Task(
            task_id=f"t{len(reply.results) + 1}",
            agent=agent,
            goal=str(call.input.get("goal", "")),
            constraints=[str(c) for c in call.input.get("constraints", [])],
            context={
                "request": request,
                "notes": call.input.get("context", ""),
                # Earlier results are passed by code too, so a chain works even if the
                # model forgets to copy them into `context`.
                "previous_results": {f"{r.task_id}:{r.agent}": r.output for r in reply.results},
            },
        )
        try:
            result = self.agents[agent].run(task)
        except LimitReached:  # a spending stop is not an agent failure: stop the whole loop
            raise
        except Exception as exc:  # a failing agent becomes an error result, not a crash
            self._log(
                "tool",
                agent=agent,
                goal=short(task.goal),
                status="error",
                error=short(str(exc)),
                **usage_fields([]),
            )
            return ToolResult(call.id, call.name, f"The {agent} agent failed: {exc}", True)

        reply.calls.append((agent, task.goal))
        reply.results.append(result)
        reply.usages += result.usages
        lines = [result.output.get("text", "")]

        if agent in CLIENT_FACING and result.output.get("brand_check", {}) is not None:
            # (brand_check None: the agent produced nothing client-facing, e.g. no draft)
            check = self._brand_check(result, reply)
            reply.checks[task.task_id] = check
            verdict = "pass" if check.passed else "FLAGGED"
            lines.append(f"[brand check: {verdict}, {check.score}/100]")
            lines += [f"  - {r.id} {r.name}: {r.reason}" for r in check.rules if not r.passed]
        lines += [f"[open question: {q}]" for q in result.open_questions]
        check = reply.checks.get(task.task_id)
        self._log(
            "tool",
            agent=agent,
            task_id=task.task_id,
            goal=short(task.goal),
            status=result.status,
            brand_score=check.score if check else None,
            brand_passed=check.passed if check else None,
            **usage_fields(result.usages),
        )
        return ToolResult(call.id, call.name, "\n".join(lines), result.status == "failed")

    def _brand_check(self, result: Result, reply: LoopReply) -> BrandCheckResult:
        if "brand_check" in result.output:  # the agent checked (and revised) its own output
            return BrandCheckResult.model_validate(result.output["brand_check"])
        check = self.checker.check(result.output.get("text", ""), self.llm_brand_check)
        if check.llm_used and self.checker.last_usage:
            reply.usages.append(self.checker.last_usage)
        return check

    # ---- the loop ----
    def handle(self, request: str, history: list[Message] | None = None) -> LoopReply:
        """history: earlier turns as plain {"role", "content": str} messages (e.g. a chat)."""
        messages: list[Message] = [*(history or []), {"role": "user", "content": request}]
        reply = LoopReply(kind="answer", text="")
        self._trace = Trace(self.trace_dir) if self.trace_dir else None
        reply.run_id = self._trace.run_id if self._trace else None
        self._log("request", request=short(request, 200), max_steps=self.max_steps)

        while reply.steps < self.max_steps:
            step = self.provider.step(self.system, messages, TOOLS, max_tokens=4000)
            reply.steps += 1
            reply.usages.append(step.usage)
            messages.append({"role": "assistant", "content": step.assistant_content})
            self._log(
                "model",
                step=reply.steps,
                tool_calls=[c.name for c in step.tool_calls],
                **usage_fields([step.usage]),
            )

            if not step.tool_calls:  # the model replied: done
                reply.text = step.text
                reply.kind = "route" if reply.calls else "answer"
                return self._done(reply)

            question = next((c for c in step.tool_calls if c.name == ASK_OWNER), None)
            if question is not None:
                reply.kind = "clarify"
                reply.text = str(question.input.get("question", step.text))
                return self._done(reply)

            results = [self._run_tool(c, request, reply) for c in step.tool_calls]
            # Every result of this turn goes back together, in one message.
            messages += self.provider.tool_result_messages(results)

        # Out of steps. Stop anyway and report what was done: never loop for ever.
        reply.kind = "limit"
        done = ", ".join(a for a, _ in reply.calls) or "nothing"
        reply.text = f"Stopped after {self.max_steps} steps (the limit). Completed: {done}."
        return self._done(reply)

    def _done(self, reply: LoopReply) -> LoopReply:
        self._log("reply", kind=reply.kind, steps=reply.steps, **usage_fields(reply.usages))
        return reply


class LoopRouter:
    """Makes the loop look like a router, so the S1-09 routing eval can score it unchanged.
    Use it with stub agents: then only the routing decisions cost anything."""

    def __init__(self, loop: AgentZeroLoop):
        self.loop = loop
        self.last = None

    def plan(self, request: str) -> RoutePlan:
        reply = self.loop.handle(request)
        total = Usage(self.loop.provider.name, self.loop.provider.model)
        for u in reply.usages:
            add_usage(total, u)
        self.last = SimpleNamespace(usage=total)
        # A run that hit the step limit still routed to whatever it called.
        kind = "clarify" if reply.kind == "clarify" else ("route" if reply.calls else "answer")
        steps = [PlanStep(agent=a, goal=g, constraints=[]) for a, g in reply.calls]
        return RoutePlan(
            kind=kind,
            steps=steps if kind == "route" else [],
            clarifying_question=reply.text if kind == "clarify" else "",
            reasoning=f"loop: {reply.kind} in {reply.steps} steps",
        )
