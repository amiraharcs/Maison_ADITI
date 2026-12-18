"""The competitor intelligence agent: how another house presents itself, and what it means
for us.

Same two-step pattern as the research agent (engine/agents/web.py): gather cited notes,
then structure them. Two kinds of grounding are checked in code:

- the descriptive sections (what the competitor does) must cite URLs that were retrieved;
- opportunities and implications (what it means for us) must cite ids of entries in OUR
  knowledge slice. A point that names no real entry would fit any brand, so it is moved to
  `generic` instead of being presented as advice. That is how "specific to the brand, not
  generic" becomes something code can check rather than a hope.

Each report is saved as Markdown in brands/<brand>/reports/competitors/ so later work (the
growth report) can reuse it without paying for the research again.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from engine.agents.web import Finding, WebResearchAgent, cite, source_list
from engine.brand import Brand
from engine.contracts import Result, Task
from engine.llm import LLMProvider, SearchResult, Source

NOTHING_FOUND = "No reliable public information found."
SECTIONS = ("positioning", "messaging", "digital_activity", "content_patterns", "audience_approach")


class Insight(BaseModel):
    point: str = Field(description="One opportunity or implication, in one or two sentences")
    knowledge_ids: list[str] = Field(description="Ids of OUR knowledge entries it relates to")
    source_urls: list[str] = Field(description="Competitor evidence it responds to (URLs)")


class CompetitorOutput(BaseModel):
    subject: str = Field(description="The house or category analysed")
    positioning: list[Finding]
    messaging: list[Finding]
    digital_activity: list[Finding]
    content_patterns: list[Finding]
    audience_approach: list[Finding]
    opportunities: list[Insight]
    implications: list[Insight]
    found_reliable_information: bool


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "report"


class CompetitorAgent(WebResearchAgent):
    name = "competitor"
    search_template = "competitor_search"
    # Our side of the comparison: how we position ourselves and whom we address.
    knowledge_areas = ("positioning", "audience")

    def __init__(
        self,
        brand: Brand,
        provider: LLMProvider,
        max_searches: int = 5,
        save_reports: bool = True,
    ):
        super().__init__(brand, provider, max_searches)
        self.save_reports = save_reports
        self.our_ids = brand.entry_ids(self.knowledge_areas)

    @property
    def reports_dir(self) -> Path:
        return self.brand.path / "reports" / "competitors"

    def _check_insights(
        self, insights: list[Insight], found: SearchResult
    ) -> tuple[list[Insight], list[str]]:
        retrieved = {s.url for s in found.sources}
        specific, generic = [], []
        for i in insights:
            ids = [k for k in i.knowledge_ids if k in self.our_ids]
            if ids:
                urls = [u for u in i.source_urls if u in retrieved]
                specific.append(Insight(point=i.point, knowledge_ids=ids, source_urls=urls))
            else:
                generic.append(i.point)
        return specific, generic

    def run(self, task: Task) -> Result:
        self.usages = []
        found = self.gather(task, "Analyse this competitor or category:")
        unverified: list[str] = []
        generic: list[str] = []

        if not found.sources:
            # Nothing citable: say so, and skip the structuring call (it would only cost).
            out = CompetitorOutput(
                subject=task.goal,
                **{section: [] for section in SECTIONS},
                opportunities=[],
                implications=[],
                found_reliable_information=False,
            )
        else:
            out = self.ask_json(self.notes_message(task.goal, found), CompetitorOutput, 4000)
            for section in SECTIONS:
                kept, dropped = self.verify(getattr(out, section), found)
                setattr(out, section, kept)
                unverified += dropped
            out.opportunities, g1 = self._check_insights(out.opportunities, found)
            out.implications, g2 = self._check_insights(out.implications, found)
            generic = g1 + g2
            if not any(getattr(out, s) for s in SECTIONS):
                out.found_reliable_information = False

        markdown = render(out, found.sources, unverified, generic)
        path = self._save(out.subject or task.goal, markdown) if self.save_reports else None
        return Result(
            task_id=task.task_id,
            agent="competitor",
            status="ok",
            output={
                "text": markdown,
                **out.model_dump(),
                "unverified": unverified,
                "generic": generic,
                "sources": [{"url": s.url, "title": s.title} for s in found.sources],
                "search_errors": found.errors,
                "report_path": str(path) if path else None,
            },
            open_questions=[] if out.found_reliable_information else [NOTHING_FOUND],
            usages=list(self.usages),
        )

    def _save(self, subject: str, markdown: str) -> Path:
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        day = datetime.now(UTC).date().isoformat()
        path = self.reports_dir / f"{day}-{slug(subject)}.md"
        path.write_text(markdown)
        return path


TITLES = {
    "positioning": "Positioning",
    "messaging": "Messaging",
    "digital_activity": "Digital activity",
    "content_patterns": "Content patterns",
    "audience_approach": "Audience approach",
}


def render(
    out: CompetitorOutput, sources: list[Source], unverified: list[str], generic: list[str]
) -> str:
    day = datetime.now(UTC).date().isoformat()
    lines = [f"# Competitor report: {out.subject}", "", f"_Generated {day}. Verify before use._"]
    if not out.found_reliable_information:
        return "\n".join([*lines, "", NOTHING_FOUND, ""])

    for section, title in TITLES.items():
        findings: list[Finding] = getattr(out, section)
        lines += ["", f"## {title}", ""]
        lines += [f"- {f.claim} {cite(f.source_urls, sources)}" for f in findings] or ["- (none)"]

    for title, insights in (
        ("Opportunities", out.opportunities),
        ("Implications for us", out.implications),
    ):
        lines += ["", f"## {title}", ""]
        lines += [
            f"- {i.point} {cite(i.source_urls, sources)} (ours: {', '.join(i.knowledge_ids)})"
            for i in insights
        ] or ["- (none)"]

    if unverified or generic:
        lines += ["", "## Set aside", ""]
        lines += [f"- Unverified (no retrieved source): {c}" for c in unverified]
        lines += [f"- Generic (not tied to our knowledge): {c}" for c in generic]
    lines += ["", "## Sources", "", *source_list(sources), ""]
    return "\n".join(lines)
