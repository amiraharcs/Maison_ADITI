"""The content agent: a brief in, brand-true copy out.

The loop is generate -> check -> revise (a "self-correction loop"):

1. Generate three drafts in one structured-output call.
2. Brand-check every draft.
3. A draft that fails is sent back once with the exact failure reasons, and re-checked.
4. Return the best draft, with all drafts and their checks for transparency.

Feedback that names the precise problem ("V01 found 'iconic'") works far better than
"try again", because the model knows exactly what to change.
"""

from __future__ import annotations

import json
import re

from pydantic import BaseModel, Field

from engine.agents.base import LLMAgent
from engine.agents.brand_check import BrandChecker, BrandCheckResult
from engine.brand import Brand
from engine.contracts import Result, Task
from engine.lessons import MEMORY_OFF, store_for
from engine.llm import LLMProvider

DRAFT_COUNT = 3
APPROVED_EXAMPLES = "examples/approved.md"

# Platform conventions. These are facts about the platforms, not about a brand; a brand's
# own platform rules (hashtags, tone per channel) belong in brands/<brand>/prompts/content.md.
PLATFORMS: dict[str, str] = {
    "instagram": "An Instagram caption. The first line carries the image or idea, because only "
    "the start shows before 'more'. Line breaks are fine. Under about 80 words.",
    "linkedin": "A LinkedIn post. A clear first sentence, short paragraphs, a professional "
    "register. Under about 150 words.",
    "newsletter": "A newsletter passage. First line 'Subject: ...', second line 'Preview: ...', "
    "then a body of one to three short paragraphs.",
    "website": "Website copy. A short headline on the first line, then one or two short "
    "paragraphs.",
    "short-video": "A short-form video idea. A one-line concept, then 3 to 6 numbered shots, "
    "each with what is seen and any on-screen text or voice-over line.",
    "story": "A story sequence. 3 to 5 numbered frames, each with its image and at most one "
    "short line of text.",
    "general": "No specific platform. Keep it short unless the brief asks for more.",
}

# Words that point to a platform when the brief or constraints don't name one exactly.
PLATFORM_HINTS: dict[str, list[str]] = {
    "instagram": [r"instagram", r"\bcaption", r"\bpost\b", r"\big\b"],
    "linkedin": [r"linkedin"],
    "newsletter": [r"newsletter", r"e-?mail"],
    "website": [r"website", r"web ?page", r"landing page"],
    "short-video": [r"video", r"\breels?\b", r"tiktok", r"short-form"],
    "story": [r"\bstor(y|ies)\b"],
}


def detect_platform(*texts: str) -> str:
    text = " ".join(texts).lower()
    for platform, patterns in PLATFORM_HINTS.items():
        if any(re.search(p, text) for p in patterns):
            return platform
    return "general"


# --- what the model must return (structured output) ---
class Draft(BaseModel):
    text: str = Field(description="The finished copy, exactly as it would be published")
    rationale: str = Field(description="One or two sentences, internal: idea and platform fit")


class ContentOutput(BaseModel):
    drafts: list[Draft] = Field(description=f"Exactly {DRAFT_COUNT} distinct drafts")
    open_questions: list[str] = Field(description="Facts the brief needs that are missing")


# --- what we keep about each draft ---
class DraftRecord(BaseModel):
    text: str
    rationale: str
    check: BrandCheckResult
    revised: bool = False
    first_check: BrandCheckResult | None = None  # the check before revision, if revised


def rank(check: BrandCheckResult) -> tuple:
    """Higher is better: passing first, then fewer block failures, then a higher score."""
    return (check.passed, -check.block_failures, check.score)


def failure_lines(check: BrandCheckResult) -> list[str]:
    lines = [f"{r.id} {r.name} ({r.severity}): {r.reason}" for r in check.rules if not r.passed]
    lines += [f"unsupported fact: {f}" for f in check.fact_issues]
    return lines


class ContentAgent(LLMAgent):
    name = "content"
    # The slice: positioning and archetypes for meaning, collection for exact facts.
    # Philosophy and audience stay out to keep the prompt smaller.
    knowledge_areas = ("positioning", "archetypes", "collection")

    def __init__(
        self,
        brand: Brand,
        provider: LLMProvider,
        checker: BrandChecker | None = None,
        use_llm_check: bool = True,
        max_revisions: int = 1,
    ):
        super().__init__(brand, provider)
        # The checker is passed in (dependency injection), so tests can use a free
        # pattern-only checker and real runs can use the LLM judge.
        self.checker = checker or BrandChecker(brand, provider)
        self.use_llm_check = use_llm_check
        self.max_revisions = max_revisions

    def prompt_parts(self) -> dict[str, str]:
        return {**super().prompt_parts(), "examples": self.examples_block()}

    def examples_block(self) -> str:
        """PROVISIONAL (S2-03): waits for the owner's approved copy.

        Two sources: brands/<brand>/examples/approved.md (the owner's approved writing,
        git-ignored like the rest of the brand folder) and the approved rewrites saved with
        lessons (S2-06). Loaded once into the system prompt, so it is cached with it."""
        if not self.brand.memory_enabled:
            return MEMORY_OFF
        parts = []
        approved = self.brand.read_prompt(APPROVED_EXAMPLES)
        if approved:
            parts.append(approved)
        rewrites = store_for(self.brand.path).approved_examples(self.name)
        if rewrites:
            parts.append("Approved rewrites from the owner's corrections:")
            parts += [f"- {text}" for text in rewrites]
        return "\n\n".join(parts) or "(no approved examples yet)"

    # ---- prompts ----
    def _brief_message(self, task: Task, platform: str) -> str:
        parts = [
            f"<brief>\n{task.goal}\n</brief>",
            f"<platform>\n{platform}: {PLATFORMS[platform]}\n</platform>",
        ]
        if task.constraints:
            parts.append("<constraints>\n" + "\n".join(f"- {c}" for c in task.constraints))
            parts[-1] += "\n</constraints>"
        earlier = task.context.get("previous_results")
        if earlier:
            # Results from earlier agents in the chain (e.g. research), passed as data.
            parts.append(f"<context>\n{json.dumps(earlier, indent=2, sort_keys=True)}\n</context>")
        parts.append(f"Write {DRAFT_COUNT} drafts.")
        return "\n\n".join(parts)

    @staticmethod
    def _revision_message(task: Task, platform: str, draft: Draft, check: BrandCheckResult) -> str:
        failures = "\n".join(f"- {line}" for line in failure_lines(check))
        return (
            "A draft you wrote failed the brand check. Rewrite it so that it passes: fix every "
            "failure below, keep its idea, platform fit and length, and add no new facts.\n\n"
            f"<brief>\n{task.goal}\n</brief>\n\n"
            f"<platform>\n{platform}: {PLATFORMS[platform]}\n</platform>\n\n"
            f"<draft>\n{draft.text}\n</draft>\n\n"
            f"<failures>\n{failures}\n</failures>"
        )

    # ---- the loop ----
    def _check(self, text: str) -> BrandCheckResult:
        result = self.checker.check(text, use_llm=self.use_llm_check)
        if result.llm_used and self.checker.last_usage:
            self.usages.append(self.checker.last_usage)
        return result

    def _improve(self, task: Task, platform: str, draft: Draft) -> DraftRecord:
        check = self._check(draft.text)
        record = DraftRecord(text=draft.text, rationale=draft.rationale, check=check)
        for _ in range(self.max_revisions):
            if record.check.passed:
                break
            revised = self.ask_json(
                self._revision_message(task, platform, draft, record.check), Draft, max_tokens=2000
            )
            check = self._check(revised.text)
            # Keep the revision only if it is actually better (a rewrite can make things worse).
            if rank(check) > rank(record.check):
                record = DraftRecord(
                    text=revised.text,
                    rationale=revised.rationale,
                    check=check,
                    revised=True,
                    first_check=record.check,
                )
            draft = revised
        return record

    def run(self, task: Task) -> Result:
        self.usages = []
        platform = task.context.get("platform") or detect_platform(task.goal, *task.constraints)
        if platform not in PLATFORMS:
            platform = "general"

        out = self.ask_json(self._brief_message(task, platform), ContentOutput)
        drafts = out.drafts[:DRAFT_COUNT]
        if not drafts:
            return Result(
                task_id=task.task_id,
                agent="content",
                status="failed",
                output={"text": "", "error": "the model returned no drafts"},
                usages=list(self.usages),
            )

        records = [self._improve(task, platform, d) for d in drafts]
        best_index = max(range(len(records)), key=lambda i: rank(records[i].check))
        best = records[best_index]
        return Result(
            task_id=task.task_id,
            agent="content",
            status="ok",
            output={
                "text": best.text,
                "rationale": best.rationale,
                "platform": platform,
                "best": best_index,
                "drafts": [
                    {
                        "text": r.text,
                        "rationale": r.rationale,
                        "passed": r.check.passed,
                        "score": r.check.score,
                        "revised": r.revised,
                        "first_pass": (r.first_check or r.check).passed,
                    }
                    for r in records
                ],
                # The orchestrator reuses this instead of paying for a second check.
                "brand_check": best.check.model_dump(),
            },
            open_questions=out.open_questions,
            usages=list(self.usages),
        )
