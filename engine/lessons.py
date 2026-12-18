"""Feedback loop v0: the owner's corrections become saved lessons that every agent reads.

This is memory without fine-tuning. The model's weights never change; instead a short,
general lesson is written to brands/<brand>/lessons/L001.yaml and added to the system
prompt of the agents it applies to. One readable file per lesson means the owner can open,
edit or delete any of them, and every change to behaviour can be traced to a file.

Keeping memory small and relevant matters as much as keeping it at all: each agent loads
only the lessons for itself (plus those for "all"), newest first, up to a cap.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from engine.llm import LLMProvider, Usage
from engine.prompts import load_template

LessonAgent = Literal["all", "agent_zero", "content", "research", "seo", "competitor", "crm"]
AGENTS: tuple[str, ...] = LessonAgent.__args__  # type: ignore[attr-defined]
MAX_LESSONS_PER_AGENT = 20  # keeps prompts short; the newest lessons win
ID_PATTERN = re.compile(r"^L(\d{3,})$")


class LessonDraft(BaseModel):
    """What the model returns (structured output)."""

    lesson: str = Field(description="One general rule, under 30 words, in the imperative")
    applies_when: str = Field(description="When the rule applies, in a few words")
    approved_example: str = Field(
        description="The owner's corrected text, if they gave one, else an empty string"
    )


class Lesson(BaseModel):
    id: str
    agent: LessonAgent
    lesson: str
    applies_when: str = ""
    approved_example: str = ""
    original: str
    correction: str
    created: str


class LessonStore:
    def __init__(self, folder: Path):
        self.folder = folder

    def all(self) -> list[Lesson]:
        if not self.folder.exists():
            return []
        lessons = [Lesson(**yaml.safe_load(p.read_text())) for p in self.folder.glob("L*.yaml")]
        return sorted(lessons, key=lambda lesson: int(lesson.id[1:]))

    def next_id(self) -> str:
        numbers = [int(lesson.id[1:]) for lesson in self.all()]
        return f"L{max(numbers, default=0) + 1:03d}"

    def save(self, lesson: Lesson) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{lesson.id}.yaml"
        path.write_text(yaml.safe_dump(lesson.model_dump(), sort_keys=False, allow_unicode=True))
        return path

    def delete(self, lesson_id: str) -> bool:
        if not ID_PATTERN.match(lesson_id):  # never build a path from unchecked input
            return False
        path = self.folder / f"{lesson_id}.yaml"
        if not path.exists():
            return False
        path.unlink()
        return True

    def for_agent(self, agent: str) -> list[Lesson]:
        relevant = [lesson for lesson in self.all() if lesson.agent in (agent, "all")]
        return relevant[-MAX_LESSONS_PER_AGENT:]

    def block(self, agent: str) -> str:
        """The lessons as prompt text. Sorted by id, so the prompt only changes (and the
        prompt cache only resets) when a lesson is added or removed."""
        lessons = self.for_agent(agent)
        if not lessons:
            return "(no lessons yet)"
        lines = []
        for lesson in lessons:
            when = f" (when: {lesson.applies_when})" if lesson.applies_when else ""
            lines.append(f"- [{lesson.id}] {lesson.lesson}{when}")
        return "\n".join(lines)

    def approved_examples(self, agent: str) -> list[str]:
        return [x.approved_example for x in self.for_agent(agent) if x.approved_example.strip()]


def store_for(brand_path: Path) -> LessonStore:
    return LessonStore(brand_path / "lessons")


MEMORY_OFF = "(memory layers off for this run)"


def lessons_block(brand, agent: str) -> str:
    """The lessons for one agent's prompt, or a fixed marker when memory is off (ablation)."""
    if not brand.memory_enabled:
        return MEMORY_OFF
    return store_for(brand.path).block(agent)


def learn(
    provider: LLMProvider,
    brand_name: str,
    agent: str,
    original: str,
    correction: str,
    store: LessonStore,
) -> tuple[Lesson, Usage]:
    """Turn one correction into one general lesson, and save it."""
    system = load_template("lesson").format(brand_name=brand_name)
    user = (
        f"<agent>\n{agent}\n</agent>\n\n"
        f"<original>\n{original}\n</original>\n\n"
        f"<correction>\n{correction}\n</correction>"
    )
    completion = provider.complete_json(
        system, [{"role": "user", "content": user}], LessonDraft, max_tokens=1000
    )
    draft: LessonDraft = completion.parsed  # type: ignore[assignment]
    lesson = Lesson(
        id=store.next_id(),
        agent=agent,  # type: ignore[arg-type]
        lesson=draft.lesson.strip(),
        applies_when=draft.applies_when.strip(),
        approved_example=draft.approved_example.strip(),
        original=original,
        correction=correction,
        created=datetime.now(UTC).date().isoformat(),
    )
    store.save(lesson)
    return lesson, completion.usage
