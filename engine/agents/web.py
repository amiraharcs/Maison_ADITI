"""Shared base for agents that research the web: the research and competitor agents.

The pattern, used by both:

1. Gather: one web-search call returns notes in which every fact carries a citation.
   The search prompt gets only the brand's one-line description, never its knowledge
   base: confidential brand text has no place in search queries (data minimisation).
2. Structure: a structured-output call turns the notes into the agent's own schema,
   with the brand's knowledge slice in the (cached) system prompt.
3. Verify in code: a claim is kept only if it cites a URL that step 1 really retrieved.
   The model is asked to cite; code checks that it did.
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, Field

from engine.agents.base import LLMAgent
from engine.brand import Brand
from engine.contracts import Task
from engine.llm import LLMProvider, SearchResult, Source
from engine.prompts import load_template


class Finding(BaseModel):
    claim: str = Field(description="One fact, in one sentence")
    source_urls: list[str] = Field(description="URLs from <sources> that support the claim")


class WebResearchAgent(LLMAgent):
    search_template: ClassVar[str]  # engine/prompts/<this>.md, the gather step's system prompt

    def __init__(self, brand: Brand, provider: LLMProvider, max_searches: int = 5):
        super().__init__(brand, provider)
        self.max_searches = max_searches  # cost control: each search is billed
        self.search_system = load_template(self.search_template).format(
            brand_name=brand.config.display_name,
            brand_description=brand.config.description,
        )

    def gather(self, task: Task, intro: str) -> SearchResult:
        prompt = f"{intro}\n{task.goal}"
        if task.constraints:
            prompt += "\n\nFocus:\n" + "\n".join(f"- {c}" for c in task.constraints)
        result = self.provider.search(self.search_system, prompt, max_uses=self.max_searches)
        self.usages.append(result.usage)
        return result

    @staticmethod
    def notes_message(subject: str, found: SearchResult) -> str:
        sources = "\n".join(f"[{i}] {s.title} {s.url}" for i, s in enumerate(found.sources, 1))
        return (
            f"<subject>\n{subject}\n</subject>\n\n"
            f"<notes>\n{found.text}\n</notes>\n\n"
            f"<sources>\n{sources}\n</sources>"
        )

    @staticmethod
    def verify(findings: list[Finding], found: SearchResult) -> tuple[list[Finding], list[str]]:
        """Split findings into (verified, unverified claims), by the URLs actually retrieved."""
        retrieved = {s.url for s in found.sources}
        verified, unverified = [], []
        for f in findings:
            urls = [u for u in f.source_urls if u in retrieved]
            if urls:
                verified.append(Finding(claim=f.claim, source_urls=urls))
            else:
                unverified.append(f.claim)
        return verified, unverified


def cite(urls: list[str], sources: list[Source]) -> str:
    """[n] markers for the given URLs, numbered as in `sources`."""
    number = {s.url: i for i, s in enumerate(sources, start=1)}
    return "".join(f"[{number[u]}]" for u in urls if u in number)


def source_list(sources: list[Source]) -> list[str]:
    return [f"[{i}] {s.title or s.url} {s.url}" for i, s in enumerate(sources, start=1)]
