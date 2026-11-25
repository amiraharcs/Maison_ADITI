"""The LLM provider layer: one small interface, several back ends.

Agents only ever call `provider.complete(...)` or `provider.complete_json(...)`.
Which model answers is a setting (PROVIDER in .env), not a code change:

- anthropic: Claude through the official SDK (needs ANTHROPIC_API_KEY)
- ollama:    a free local model on your own computer (no data leaves it)
- fake:      scripted answers for tests (no network, no cost)
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel

from engine.config import Settings

T = TypeVar("T", bound=BaseModel)
Message = dict[str, str]  # {"role": "user" | "assistant", "content": "..."}


@dataclass
class Usage:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass
class Completion:
    text: str
    usage: Usage
    parsed: BaseModel | None = None


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(self, system: str, messages: list[Message], max_tokens: int = 4000) -> Completion:
        """Return a plain-text answer."""
        ...

    def complete_json(
        self, system: str, messages: list[Message], schema: type[T], max_tokens: int = 4000
    ) -> Completion:
        """Return an answer that is guaranteed to match `schema` (in `.parsed`)."""
        ...


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, settings: Settings):
        import anthropic

        if settings.anthropic_api_key is None:
            raise RuntimeError("PROVIDER=anthropic needs ANTHROPIC_API_KEY in .env")
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())
        self.model = settings.model
        self.effort = settings.effort

    def _system(self, system: str) -> list[dict]:
        # The system prompt (brand knowledge + voice) is identical on every call,
        # so we mark it for prompt caching: repeat reads cost about 10%.
        return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

    def _usage(self, response) -> Usage:
        u = response.usage
        return Usage(
            provider=self.name,
            model=self.model,
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=u.cache_read_input_tokens or 0,
            cache_write_tokens=u.cache_creation_input_tokens or 0,
        )

    def complete(self, system: str, messages: list[Message], max_tokens: int = 4000) -> Completion:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=self._system(system),
            messages=messages,
            output_config={"effort": self.effort},
        )
        _check_stop(response)
        text = "".join(b.text for b in response.content if b.type == "text")
        return Completion(text=text, usage=self._usage(response))

    def complete_json(
        self, system: str, messages: list[Message], schema: type[T], max_tokens: int = 4000
    ) -> Completion:
        # Structured outputs: the API constrains the reply to the Pydantic schema
        # and the SDK validates it, so we never parse half-broken JSON.
        response = self.client.messages.parse(
            model=self.model,
            max_tokens=max_tokens,
            system=self._system(system),
            messages=messages,
            output_format=schema,
            output_config={"effort": self.effort},
        )
        _check_stop(response)
        return Completion(
            text=response.parsed_output.model_dump_json(),
            usage=self._usage(response),
            parsed=response.parsed_output,
        )


def _check_stop(response) -> None:
    if response.stop_reason == "refusal":
        raise RuntimeError("The model declined this request.")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("The answer was cut off (max_tokens). Raise the limit.")


class OllamaProvider:
    """A local model served by Ollama (https://ollama.com). Free, and data stays on the machine."""

    name = "ollama"

    def __init__(self, settings: Settings):
        import httpx2

        self.http = httpx2.Client(base_url=settings.ollama_url, timeout=300)
        self.model = settings.ollama_model

    def _chat(self, system: str, messages: list[Message], fmt: dict | None) -> tuple[str, Usage]:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "options": {"temperature": 0, "num_ctx": 32768},
        }
        if fmt is not None:
            body["format"] = fmt  # Ollama constrains output to this JSON schema
        r = self.http.post("/api/chat", json=body)
        r.raise_for_status()
        data = r.json()
        usage = Usage(
            provider=self.name,
            model=self.model,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
        )
        return data["message"]["content"], usage

    def complete(self, system: str, messages: list[Message], max_tokens: int = 4000) -> Completion:
        text, usage = self._chat(system, messages, None)
        return Completion(text=text, usage=usage)

    def complete_json(
        self, system: str, messages: list[Message], schema: type[T], max_tokens: int = 4000
    ) -> Completion:
        text, usage = self._chat(system, messages, schema.model_json_schema())
        return Completion(text=text, usage=usage, parsed=schema.model_validate_json(text))


@dataclass
class FakeProvider:
    """Answers from a function you supply. For tests: no network, no cost, repeatable."""

    reply: Callable[[str, list[Message]], str]
    name: str = "fake"
    model: str = "fake-model"
    calls: list[tuple[str, list[Message]]] = field(default_factory=list)

    def complete(self, system: str, messages: list[Message], max_tokens: int = 4000) -> Completion:
        self.calls.append((system, messages))
        text = self.reply(system, messages)
        return Completion(text=text, usage=Usage(self.name, self.model, len(system) // 4, 10))

    def complete_json(
        self, system: str, messages: list[Message], schema: type[T], max_tokens: int = 4000
    ) -> Completion:
        completion = self.complete(system, messages, max_tokens)
        completion.parsed = schema.model_validate(json.loads(completion.text))
        return completion


def get_provider(settings: Settings) -> LLMProvider:
    if settings.provider == "anthropic":
        return AnthropicProvider(settings)
    if settings.provider == "ollama":
        return OllamaProvider(settings)
    raise ValueError(f"Unknown PROVIDER {settings.provider!r}. Use anthropic or ollama.")
