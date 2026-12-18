"""Shared plumbing for specialist agents that call a model.

Each agent's system prompt is built once, from these layers (most generic first):

1. engine/prompts/<name>.md          the job, in brand-agnostic words
2. brands/<brand>/prompts/<name>.md  optional brand-specific guidance for this agent
3. a knowledge slice                 only the knowledge areas this agent needs
4. brands/<brand>/voice.md           the brand's voice rules
5. lessons                           the owner's saved corrections for this agent (#18)

Why build it once: the system prompt is identical on every call, so Claude's prompt cache
can serve it at about 10% of the normal input price. Anything that changes per request
(the brief, the platform, constraints) goes in the user message instead.
"""

from __future__ import annotations

from typing import ClassVar, TypeVar

from pydantic import BaseModel

from engine.brand import Brand
from engine.lessons import lessons_block
from engine.llm import LLMProvider, Usage
from engine.prompts import load_template

T = TypeVar("T", bound=BaseModel)


class LLMAgent:
    name: ClassVar[str]
    # Which knowledge areas to load. None loads all of them.
    knowledge_areas: ClassVar[tuple[str, ...] | None] = None

    def __init__(self, brand: Brand, provider: LLMProvider):
        self.brand = brand
        self.provider = provider
        self.system = load_template(self.name).format(**self.prompt_parts())
        self.usages: list[Usage] = []  # calls made during the current run

    def prompt_parts(self) -> dict[str, str]:
        """The values for the template's {placeholders}. Subclasses may add more."""
        return {
            "brand_name": self.brand.config.display_name,
            "brand_prompt": self.brand.read_prompt(
                f"prompts/{self.name}.md", "(no brand-specific guidance)"
            ),
            "knowledge": self.brand.knowledge_block(self.knowledge_areas),
            "voice": self.brand.read_file("voice.md", "(no voice rules yet)").strip(),
            "lessons": lessons_block(self.brand, self.name),
        }

    def ask_json(self, user: str, schema: type[T], max_tokens: int = 4000) -> T:
        """One structured-output call. Usage is recorded so the caller can log cost."""
        completion = self.provider.complete_json(
            self.system, [{"role": "user", "content": user}], schema, max_tokens=max_tokens
        )
        self.usages.append(completion.usage)
        return completion.parsed  # type: ignore[return-value]
