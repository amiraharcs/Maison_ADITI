"""Run a brand's Agent Zero test questions and report how many pass."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from engine.agents.agent_zero import AgentZero
from engine.llm import Usage


@dataclass
class QAResult:
    id: str
    question: str
    answer: str
    passed: bool
    reason: str
    usage: Usage


def grade(answer: str, item: dict) -> tuple[bool, str]:
    if item.get("expect_unknown"):
        ok = AgentZero.flagged_unknown(answer)
        return ok, "flagged as not in materials" if ok else "should have said it's not in materials"
    if AgentZero.flagged_unknown(answer):
        return False, "said 'not in materials' but the answer is in the knowledge base"
    text = answer.lower()
    missing = [group for group in item["expect"] if not any(p.lower() in text for p in group)]
    return (not missing), "ok" if not missing else f"missing one of {missing}"


def run_qa(agent: AgentZero, questions_file: Path) -> list[QAResult]:
    items = yaml.safe_load(questions_file.read_text())["questions"]
    results = []
    for item in items:
        # Each question is asked fresh (remember=False), so one answer can't leak into the next.
        completion = agent.ask(item["question"], remember=False)
        passed, reason = grade(completion.text, item)
        results.append(
            QAResult(
                item["id"], item["question"], completion.text, passed, reason, completion.usage
            )
        )
    return results


@dataclass
class RouteResult:
    id: str
    request: str
    expected: str
    got: str
    passed: bool
    usage: Usage | None


def _describe_plan(kind: str, agents: list[str]) -> str:
    return kind if kind != "route" else " -> ".join(agents)


def run_router_eval(router, requests_file: Path) -> list[RouteResult]:
    items = yaml.safe_load(requests_file.read_text())["requests"]
    results = []
    for item in items:
        expect = item["expect"]
        kind = item.get("kind", "route" if expect else "answer")
        plan = router.plan(item["request"])
        got_agents = [s.agent for s in plan.steps] if plan.kind == "route" else []
        passed = plan.kind == kind and got_agents == expect
        usage = router.last.usage if getattr(router, "last", None) else None
        results.append(
            RouteResult(
                item["id"],
                item["request"],
                _describe_plan(kind, expect),
                _describe_plan(plan.kind, got_agents),
                passed,
                usage,
            )
        )
    return results


@dataclass
class ContentEvalResult:
    id: str
    brief: str
    platform: str
    best_text: str
    best_passed: bool
    drafts: list[dict]  # as returned by the content agent
    usages: list[Usage]


def run_content_eval(agent, briefs_file: Path) -> list[ContentEvalResult]:
    from engine.contracts import Task

    items = yaml.safe_load(briefs_file.read_text())["briefs"]
    results = []
    for item in items:
        context = {"platform": item["platform"]} if item.get("platform") else {}
        task = Task(
            task_id=item["id"],
            agent="content",
            goal=item["brief"],
            context=context,
            constraints=item.get("constraints", []),
        )
        r = agent.run(task)
        results.append(
            ContentEvalResult(
                item["id"],
                item["brief"],
                r.output.get("platform", ""),
                r.output.get("text", ""),
                r.output.get("brand_check", {}).get("passed", False),
                r.output.get("drafts", []),
                r.usages,
            )
        )
    return results
