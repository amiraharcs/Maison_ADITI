"""The SEO / digital discovery agent: a topic in, a content plan that respects the boundary.

PROVISIONAL (S3-03): the discovery boundary (engine/discovery.py) waits for the owner.

1. Boundary first, in code: an off-limits topic is refused before anything costs money.
2. Gather cited notes on how the topic appears in search today (web search).
3. Structure them into an SEOOutput, with the brand's knowledge and boundary in the prompt.
4. Check the titles and meta descriptions:
   - per item, free: length limits, banned terms, the brand's regex rules;
   - all items together, one LLM-judge call (batching: one call instead of six).
   Failures get one revision; anything still failing is dropped, never shown as usable.
5. Hand-off: `content_task` is ready to pass to the content agent (a chain).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from engine.agents.brand_check import BrandChecker, BrandCheckResult
from engine.agents.web import Finding, WebResearchAgent, cite, source_list
from engine.brand import Brand
from engine.contracts import Result, Task
from engine.discovery import DiscoveryBoundary, load_boundary
from engine.llm import LLMProvider

TITLE_MAX, META_MAX = 60, 155  # "under": a title must be at most 59 characters
OPTIONS = 3


class SEOOutput(BaseModel):
    topic: str
    within_boundary: bool
    boundary_reason: str = Field(description="Why it is or is not within the boundary")
    search_intent: str
    evidence: list[Finding] = Field(description="Facts behind the search intent, with sources")
    content_opportunities: list[str]
    brand_angle: str
    content_structure: list[str] = Field(description="Section headings, in order")
    titles: list[str] = Field(description=f"{OPTIONS} options, each under {TITLE_MAX} characters")
    meta_descriptions: list[str] = Field(
        description=f"{OPTIONS} options, each under {META_MAX} characters"
    )
    content_brief: str = Field(description="One paragraph a writer could work from")


class SEOCopy(BaseModel):
    titles: list[str]
    meta_descriptions: list[str]


class SEOAgent(WebResearchAgent):
    name = "seo"
    search_template = "seo_search"
    knowledge_areas = ("positioning", "audience")

    def __init__(
        self,
        brand: Brand,
        provider: LLMProvider,
        checker: BrandChecker | None = None,
        use_llm_check: bool = True,
        max_searches: int = 3,
    ):
        self.boundary: DiscoveryBoundary = load_boundary(brand)  # needed by prompt_parts
        super().__init__(brand, provider, max_searches)
        self.checker = checker or BrandChecker(brand, provider)
        self.use_llm_check = use_llm_check

    def prompt_parts(self) -> dict[str, str]:
        return {**super().prompt_parts(), "boundary": self.boundary.prompt_text()}

    # ---- checks ----
    def item_problems(self, text: str, limit: int) -> list[str]:
        problems = []
        if len(text) >= limit:
            problems.append(f"{len(text)} characters, must be under {limit}")
        problems += [f'banned term "{t}"' for t in self.boundary.banned_in(text)]
        check = self.checker.check(text, use_llm=False)  # regex rules only: free
        problems += [f"{r.id} {r.name}: {r.reason}" for r in check.rules if not r.passed]
        return problems

    def judge_all(self, titles: list[str], metas: list[str]) -> BrandCheckResult:
        """One brand check over every title and meta together."""
        block = "\n".join([*titles, *metas])
        check = self.checker.check(block, use_llm=self.use_llm_check)
        if check.llm_used and self.checker.last_usage:
            self.usages.append(self.checker.last_usage)
        return check

    def _report(self, titles: list[str], metas: list[str]) -> list[str]:
        lines = [f'title "{t}": {p}' for t in titles for p in self.item_problems(t, TITLE_MAX)]
        lines += [f'meta "{m}": {p}' for m in metas for p in self.item_problems(m, META_MAX)]
        return lines

    def _clean(self, items: list[str], limit: int) -> list[str]:
        kept = [x.strip() for x in items if x.strip() and not self.item_problems(x, limit)]
        return list(dict.fromkeys(kept))[:OPTIONS]  # unique, in order

    # ---- run ----
    def run(self, task: Task) -> Result:
        self.usages = []
        topic = task.goal
        area = self.boundary.off_limits_match(topic)
        if area:
            return self._refused(task, f'The topic falls under "{area}", which is off limits.')

        found = self.gather(task, "How does this topic appear in search today?")
        out = self.ask_json(self.notes_message(topic, found), SEOOutput, max_tokens=4000)
        if not out.within_boundary:
            return self._refused(task, out.boundary_reason)

        cautions = []
        if not found.sources:
            cautions.append("No current search results were found: the intent is an estimate.")
        out.evidence, unverified = self.verify(out.evidence, found)
        cautions += [f"Unverified (no retrieved source): {c}" for c in unverified]

        problems = self._report(out.titles, out.meta_descriptions)
        check = self.judge_all(out.titles, out.meta_descriptions)
        if not check.passed:
            problems += [f"{r.id} {r.name}: {r.reason}" for r in check.rules if not r.passed]
            problems += [f"unsupported fact: {f}" for f in check.fact_issues]

        titles, metas = out.titles, out.meta_descriptions
        if problems:
            fix = self.ask_json(self._revision(titles, metas, problems), SEOCopy, max_tokens=1500)
            titles, metas = [*fix.titles, *titles], [*fix.meta_descriptions, *metas]

        out.titles, out.meta_descriptions = (
            self._clean(titles, TITLE_MAX),
            self._clean(metas, META_MAX),
        )
        if problems:  # re-judge the final set, since it changed
            check = self.judge_all(out.titles, out.meta_descriptions)
        if not out.titles or not out.meta_descriptions:
            cautions.append("No title or meta description passed every check; write them by hand.")
        if not check.passed:
            cautions.append("The titles and metas did not pass the brand check together.")

        output = {
            **out.model_dump(),
            "cautions": cautions,
            "sources": [{"url": s.url, "title": s.title} for s in found.sources],
            "boundary_is_default": self.boundary.is_default,
            "brand_check": check.model_dump(),
            "content_task": {
                "goal": out.content_brief,
                "constraints": [f"Section: {h}" for h in out.content_structure],
                "platform": "website",
            },
        }
        output["text"] = render(output, found.sources)
        return Result(
            task_id=task.task_id, agent="seo", status="ok", output=output, usages=list(self.usages)
        )

    def _refused(self, task: Task, reason: str) -> Result:
        output = {
            "topic": task.goal,
            "within_boundary": False,
            "boundary_reason": reason,
            "brand_check": None,  # nothing client-facing was produced
            "content_task": None,
            "text": f"Outside the discovery boundary: {reason}",
        }
        return Result(
            task_id=task.task_id, agent="seo", status="ok", output=output, usages=list(self.usages)
        )

    @staticmethod
    def _revision(titles: list[str], metas: list[str], problems: list[str]) -> str:
        listed = "\n".join(f"- {p}" for p in problems)
        return (
            f"Some titles or meta descriptions failed review. Write {OPTIONS} new titles (each "
            f"under {TITLE_MAX} characters) and {OPTIONS} new meta descriptions (each under "
            f"{META_MAX}) that fix every problem below, in the brand's voice.\n\n"
            "<titles>\n" + "\n".join(titles) + "\n</titles>\n\n"
            "<meta_descriptions>\n" + "\n".join(metas) + "\n</meta_descriptions>\n\n"
            f"<problems>\n{listed}\n</problems>"
        )


def content_task(seo: Result, task_id: str = "t-content") -> Task | None:
    """The chain: turn an SEO result into the content agent's task."""
    spec = seo.output.get("content_task")
    if not spec:
        return None
    return Task(
        task_id=task_id,
        agent="content",
        goal=spec["goal"],
        constraints=spec["constraints"],
        context={"platform": spec["platform"], "previous_results": {seo.task_id: seo.output}},
    )


def render(o: dict, sources) -> str:
    lines = [
        f"Topic: {o['topic']}",
        f"Search intent: {o['search_intent']}",
        *(f"- {f['claim']} {cite(f['source_urls'], sources)}" for f in o["evidence"]),
        "",
        "Opportunities:",
        *(f"- {x}" for x in o["content_opportunities"]),
        "",
        f"Brand angle: {o['brand_angle']}",
        "",
        "Structure:",
        *(f"{i}. {h}" for i, h in enumerate(o["content_structure"], start=1)),
        "",
        "Titles:",
        *(f"- {t} ({len(t)})" for t in o["titles"]),
        "Meta descriptions:",
        *(f"- {m} ({len(m)})" for m in o["meta_descriptions"]),
        "",
        f"Content brief: {o['content_brief']}",
        *(f"Caution: {c}" for c in o["cautions"]),
    ]
    if o["boundary_is_default"]:
        lines.append("Note: the brand has no discovery.yaml yet; a conservative default applied.")
    if sources:
        lines += ["", "Sources:", *source_list(sources)]
    return "\n".join(lines)
