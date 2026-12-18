"""The research agent: profile a person, organisation, brand or topic, with sources.

Two steps, each with one job:

1. Gather cited notes with web search (engine/agents/web.py has the shared pattern).
2. Structure them into a ResearchOutput, using the brand's knowledge slice to judge
   relevance and suggest an approach.

Grounding is then checked in code: a background claim whose sources were not actually
retrieved in step 1 is moved to `unverified` instead of being trusted.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from engine.agents.web import Finding, WebResearchAgent, cite, source_list
from engine.contracts import Result, Task
from engine.llm import SearchResult, Source

NOTHING_FOUND = "No reliable public information found."


class ResearchOutput(BaseModel):
    summary: str = Field(description="Who or what this is, in two or three sentences")
    relevance: str = Field(description="Why it may matter to the brand")
    background: list[Finding] = Field(description="Key facts, each with its sources")
    connection: str = Field(description="A possible point of connection with the brand")
    next_step: str = Field(description="One recommended next step")
    approach: str = Field(description="How to approach, in the brand's manner")
    confidence: Literal["high", "medium", "low"]
    found_reliable_information: bool


def render(out: ResearchOutput, sources: list[Source], unverified: list[str]) -> str:
    """A readable version for the owner and for the next agent in a chain."""
    lines = [out.summary]
    if not out.found_reliable_information:
        return "\n".join(lines)
    lines += ["", f"Relevance: {out.relevance}", "", "Background:"]
    lines += [f"- {f.claim} {cite(f.source_urls, sources)}" for f in out.background]
    for claim in unverified:
        lines.append(f"- (unverified) {claim}")
    lines += [
        "",
        f"Connection: {out.connection}",
        f"Next step: {out.next_step}",
        f"Approach: {out.approach}",
        f"Confidence: {out.confidence}",
        "",
        "Sources:",
        *source_list(sources),
    ]
    return "\n".join(lines)


class ResearchAgent(WebResearchAgent):
    name = "research"
    search_template = "research_search"
    # Enough to judge relevance and suggest an approach; nothing about products.
    knowledge_areas = ("positioning", "audience")

    def run(self, task: Task) -> Result:
        self.usages = []
        found = self.gather(task, "Research this subject:")

        if not found.sources:
            # No citations means nothing we can stand behind. Say so, and skip the second
            # call: there is nothing to structure, so it would only cost money.
            out = ResearchOutput(
                summary=NOTHING_FOUND,
                relevance="",
                background=[],
                connection="",
                next_step="Ask the person who suggested the introduction for more context.",
                approach="",
                confidence="low",
                found_reliable_information=False,
            )
            return self._result(task, out, [], [], found)

        user = self.notes_message(task.goal, found)
        out = self.ask_json(user, ResearchOutput, max_tokens=3000)

        # Grounding check in code: keep only sources that step 1 really retrieved.
        verified, unverified = self.verify(out.background, found)
        out.background = verified
        if not verified:
            out.found_reliable_information = False
            out.confidence = "low"
        return self._result(task, out, found.sources, unverified, found)

    def _result(
        self,
        task: Task,
        out: ResearchOutput,
        sources: list[Source],
        unverified: list[str],
        found: SearchResult,
    ) -> Result:
        return Result(
            task_id=task.task_id,
            agent="research",
            status="ok",
            output={
                "text": render(out, sources, unverified),
                **out.model_dump(),
                "unverified": unverified,
                "sources": [{"url": s.url, "title": s.title} for s in sources],
                "search_errors": found.errors,
            },
            open_questions=[] if out.found_reliable_information else [NOTHING_FOUND],
            usages=list(self.usages),
        )
