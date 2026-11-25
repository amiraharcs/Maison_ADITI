"""Specialist agents. Sprint 1: stubs that honour the contract and return placeholders."""

from __future__ import annotations

from dataclasses import dataclass

from engine.contracts import AgentName, Result, Task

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
CLIENT_FACING: set[AgentName] = {"content", "crm"}


@dataclass
class StubAgent:
    name: AgentName

    def run(self, task: Task) -> Result:
        earlier = list(task.context.get("previous_results", {}).keys())
        text = f"[{self.name} agent stub] Would produce: {task.goal}"
        if earlier:
            text += f" (using results from: {', '.join(earlier)})"
        return Result(task_id=task.task_id, agent=self.name, status="ok", output={"text": text})


def get_agents() -> dict[AgentName, StubAgent]:
    return {name: StubAgent(name) for name in SPECIALISTS}
