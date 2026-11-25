"""Agent Zero's router: request -> plan (answer directly, route to agents, or clarify)."""

from __future__ import annotations

import re

from engine.agents.specialists import SPECIALISTS
from engine.brand import Brand
from engine.contracts import PlanStep, RoutePlan
from engine.llm import Completion, LLMProvider
from engine.prompts import load_template


class LLMRouter:
    """Routes with a model and structured output. Only the brand's one-line description is sent,
    not the whole knowledge base: routing doesn't need it, and it keeps each call cheap."""

    def __init__(self, brand: Brand, provider: LLMProvider):
        self.provider = provider
        agents = "\n".join(f"- {name}: {desc}" for name, desc in SPECIALISTS.items())
        self.system = load_template("router").format(
            brand_name=brand.config.display_name,
            brand_description=brand.config.description,
            agents=agents,
        )
        self.last: Completion | None = None

    def plan(self, request: str) -> RoutePlan:
        self.last = self.provider.complete_json(
            self.system, [{"role": "user", "content": request}], RoutePlan, max_tokens=1000
        )
        return self.last.parsed  # type: ignore[return-value]


# A keyword baseline: no model, no cost. Useful to show why an LLM router is worth it.
KEYWORDS: dict[str, list[str]] = {
    "content": [r"caption", r"post", r"instagram", r"hook", r"story", r"write", r"copy", r"reel"],
    "research": [r"research", r"who is", r"find out", r"background", r"profile"],
    "seo": [r"seo", r"keyword", r"search", r"google", r"meta"],
    "competitor": [r"competitor", r"compare", r"how does .* (position|market)", r"rival"],
    "crm": [r"client", r"follow[- ]up", r"collector", r"relationship", r"contact"],
}


class KeywordRouter:
    last = None

    def plan(self, request: str) -> RoutePlan:
        text = request.lower()
        hits = [a for a, pats in KEYWORDS.items() if any(re.search(p, text) for p in pats)]
        if not hits:
            return RoutePlan(
                kind="answer", steps=[], clarifying_question="", reasoning="no keyword"
            )
        steps = [PlanStep(agent=a, goal=request, constraints=[]) for a in hits]
        return RoutePlan(kind="route", steps=steps, clarifying_question="", reasoning="keywords")
