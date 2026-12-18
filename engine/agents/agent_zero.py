"""Agent Zero v0: answers brand questions using only the brand's knowledge base."""

from __future__ import annotations

from dataclasses import dataclass, field

from engine.brand import Brand
from engine.lessons import lessons_block
from engine.llm import Completion, LLMProvider, Message
from engine.prompts import load_template

UNKNOWN_MARKER = "That isn't in the brand materials yet."


def build_system_prompt(brand: Brand) -> str:
    return load_template("agent_zero").format(
        brand_prompt=brand.read_prompt("prompts/agent-zero.md"),
        knowledge=brand.knowledge_block(),
        voice=brand.read_file("voice.md", "(no voice rules yet)").strip(),
        lessons=lessons_block(brand, "agent_zero"),
    )


@dataclass
class AgentZero:
    brand: Brand
    provider: LLMProvider
    history: list[Message] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Built once: the same system prompt on every turn keeps the prompt cache warm.
        self.system = build_system_prompt(self.brand)

    def ask(self, question: str, remember: bool = True) -> Completion:
        messages = [*self.history, {"role": "user", "content": question}]
        completion = self.provider.complete(self.system, messages, max_tokens=2000)
        if remember:
            self.history = [*messages, {"role": "assistant", "content": completion.text}]
        return completion

    @staticmethod
    def flagged_unknown(answer: str) -> bool:
        return UNKNOWN_MARKER.lower().rstrip(".") in answer.lower()
