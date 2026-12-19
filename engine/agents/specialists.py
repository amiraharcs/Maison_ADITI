"""Specialist agents: the registry, plus stubs for agents not built yet.

A stub honours the Task/Result contract and returns a placeholder, so the orchestrator can
be built and tested before every agent exists."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from engine.brand import Brand
from engine.contracts import AgentName, Result, Task
from engine.llm import LLMProvider

# What each agent does. The router reads these descriptions to choose.
SPECIALISTS: dict[AgentName, str] = {
    "content": "Writes client-facing content: social captions, hooks, content concepts, "
    "story sequences, platform adaptations, newsletter or website copy.",
    "research": "Researches a person, organisation, brand or topic: who/what it is, why it "
    "matters to the brand, possible connection, recommended next step.",
    "seo": "Search and digital discovery: search intent for a topic or keyword, content "
    "opportunities, titles, meta descriptions, content briefs.",
    "competitor": "Competitor intelligence: another brand's positioning, messaging, digital "
    "activity, content patterns, audience approach, implications for us.",
    "crm": "Relationship intelligence from client records: relationship summary, next action, "
    "follow-up timing, a personal message draft (never sent automatically).",
}

# Agents whose output may reach clients, so it must pass the brand check.
# (SEO titles and meta descriptions are what searchers see.)
CLIENT_FACING: set[AgentName] = {"content", "crm", "seo"}


@dataclass
class StubAgent:
    name: AgentName

    def run(self, task: Task) -> Result:
        earlier = list(task.context.get("previous_results", {}).keys())
        text = f"[{self.name} agent stub] Would produce: {task.goal}"
        if earlier:
            text += f" (using results from: {', '.join(earlier)})"
        return Result(task_id=task.task_id, agent=self.name, status="ok", output={"text": text})


class Agent(Protocol):
    """Anything with run(task) -> Result can be a specialist."""

    def run(self, task: Task) -> Result: ...


def get_agents(
    brand: Brand | None = None,
    provider: LLMProvider | None = None,
    pick: Callable[[str], LLMProvider] | None = None,
) -> dict[AgentName, Agent]:
    """Stubs for every agent, replaced by the real ones that exist when a model is given.

    pick(agent) -> provider: the model chosen for each agent in the panel (engine/models.py).
    Without it every agent shares `provider`, as before."""
    agents: dict[AgentName, Agent] = {name: StubAgent(name) for name in SPECIALISTS}
    if brand is not None and provider is not None:
        # Imported here, not at the top: these modules import this one (a cycle otherwise).
        from engine.agents.brand_check import BrandChecker
        from engine.agents.competitor import CompetitorAgent
        from engine.agents.content import ContentAgent
        from engine.agents.crm import CRMAgent
        from engine.agents.research import ResearchAgent
        from engine.agents.seo import SEOAgent

        def use(name: str) -> LLMProvider:
            return pick(name) if pick else provider  # type: ignore[return-value]

        # The client-facing agents check their drafts with the brand check's own model.
        checker = BrandChecker(brand, use("brand_check")) if pick else None
        agents["content"] = ContentAgent(brand, use("content"), checker)
        agents["research"] = ResearchAgent(brand, use("research"))
        agents["competitor"] = CompetitorAgent(brand, use("competitor"))
        agents["crm"] = CRMAgent(brand, use("crm"), checker)
        agents["seo"] = SEOAgent(brand, use("seo"), checker)
    return agents
