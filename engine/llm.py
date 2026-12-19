"""The LLM provider layer: one small interface, several back ends.

Agents only ever call `provider.complete(...)`, `provider.complete_json(...)`,
`provider.search(...)` (web research with citations) or `provider.step(...)` (one turn
of a tool-calling loop).
Which model answers is a setting (PROVIDER in .env), not a code change:

- anthropic: Claude through the official SDK (needs ANTHROPIC_API_KEY)
- gemini:    Google Gemini through its REST API (needs GOOGLE_API_KEY)
- ollama:    a free local model on your own computer (no data leaves it)
- fake:      offline placeholders (PROVIDER=fake) or scripted answers in tests; no network,
             no cost
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from engine.config import Settings

T = TypeVar("T", bound=BaseModel)
# {"role": "user" | "assistant", "content": ...}. Content is a string, or (in a tool loop)
# whatever the provider handed back as Step.assistant_content / tool_result_messages().
Message = dict[str, Any]


@dataclass
class Usage:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    web_searches: int = 0  # server-side web searches, billed per search
    seconds: float = 0.0  # time the model took, when the back end reports it (Ollama does)


@dataclass
class Source:
    url: str
    title: str = ""
    cited_text: str = ""


@dataclass
class SearchResult:
    """Research notes from a web search. `text` carries [n] markers that point into `sources`."""

    text: str
    sources: list[Source]
    usage: Usage
    errors: list[str] = field(default_factory=list)  # e.g. "max_uses_exceeded"


@dataclass
class Completion:
    text: str
    usage: Usage
    parsed: BaseModel | None = None


# --- tool calling, in a shape that does not depend on the provider ---
@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict  # JSON Schema, with additionalProperties false (strict mode)


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass
class Step:
    """One model turn in a tool loop."""

    text: str
    tool_calls: list[ToolCall]
    stop_reason: str  # "tool_use", "end_turn", "max_tokens", ...
    usage: Usage
    assistant_content: Any  # append as {"role": "assistant", "content": this}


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

    def search(self, system: str, prompt: str, max_uses: int = 5) -> SearchResult:
        """Research `prompt` on the web; return cited notes. Not every back end can."""
        ...

    def step(
        self, system: str, messages: list[Message], tools: list[ToolSpec], max_tokens: int = 4000
    ) -> Step:
        """One turn: the model answers, or asks for tools to be run."""
        ...

    def tool_result_messages(self, results: list[ToolResult]) -> list[Message]:
        """The message(s) that carry tool results back, in this provider's format."""
        ...


def api_key(settings: Settings, provider: str) -> str | None:
    """Every provider reads its key here: the Keychain first, then .env (engine/secrets.py)."""
    from engine.secrets import KeyStore  # imported late: secrets imports config, not llm

    return KeyStore(settings).get(provider)  # type: ignore[arg-type]


def web_search_tool_type(model: str) -> str:
    """Haiku runs the basic web search tool; bigger current models get the newer version,
    which filters results with code before they reach the context (fewer tokens)."""
    return "web_search_20250305" if "haiku" in model else "web_search_20260209"


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, settings: Settings):
        import anthropic

        key = api_key(settings, "anthropic")
        if key is None:
            raise RuntimeError(
                "PROVIDER=anthropic needs a key: add it in the panel (API & billing) or set "
                "ANTHROPIC_API_KEY in .env"
            )
        self.client = anthropic.Anthropic(api_key=key)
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
            web_searches=u.server_tool_use.web_search_requests if u.server_tool_use else 0,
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

    def search(self, system: str, prompt: str, max_uses: int = 5) -> SearchResult:
        # Web search is a *server* tool: Anthropic runs the searches inside one API call, so
        # there is no tool loop on our side. max_uses caps the searches (each one is billed).
        tool = {
            "type": web_search_tool_type(self.model),
            "name": "web_search",
            "max_uses": max_uses,
        }
        user = {"role": "user", "content": prompt}
        content: list = []
        usage = Usage(self.name, self.model)
        for _ in range(MAX_CONTINUATIONS + 1):
            response = self.client.messages.create(
                model=self.model,
                max_tokens=8000,
                system=self._system(system),
                messages=[user, *([{"role": "assistant", "content": content}] if content else [])],
                tools=[tool],
                output_config={"effort": self.effort},
            )
            content += response.content
            add_usage(usage, self._usage(response))
            # pause_turn: the server's own loop hit its step limit. Send the turn back as it
            # is (no extra "continue" message) and the server picks up where it stopped.
            if response.stop_reason != "pause_turn":
                break
        _check_stop(response)
        return _collect_citations(content, usage)

    def step(
        self, system: str, messages: list[Message], tools: list[ToolSpec], max_tokens: int = 4000
    ) -> Step:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=self._system(system),
            messages=messages,
            tools=[
                # strict: the API guarantees the tool input matches the schema exactly.
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.input_schema,
                    "strict": True,
                }
                for t in tools
            ],
            # auto: the model decides. Forcing a tool ("any"/"tool") is rejected by newer
            # models, and Agent Zero must be free to answer without any tool anyway.
            tool_choice={"type": "auto"},
            output_config={"effort": self.effort},
        )
        if response.stop_reason == "refusal":
            raise RuntimeError("The model declined this request.")
        return Step(
            text="".join(b.text for b in response.content if b.type == "text"),
            tool_calls=[
                ToolCall(b.id, b.name, dict(b.input))
                for b in response.content
                if b.type == "tool_use"
            ],
            stop_reason=response.stop_reason,
            usage=self._usage(response),
            # The whole content goes back unchanged: tool_use blocks (and any thinking
            # blocks) must be in the history for the tool results to match them.
            assistant_content=response.content,
        )

    def tool_result_messages(self, results: list[ToolResult]) -> list[Message]:
        return claude_tool_results(results)


def claude_tool_results(results: list[ToolResult]) -> list[Message]:
    """ALL results in ONE user message. Splitting them over several messages works, but
    teaches the model to stop calling tools in parallel."""
    return [
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": r.call_id,
                    "content": r.content,
                    "is_error": r.is_error,
                }
                for r in results
            ],
        }
    ]


MAX_CONTINUATIONS = 3


def add_usage(total: Usage, part: Usage) -> None:
    total.input_tokens += part.input_tokens
    total.output_tokens += part.output_tokens
    total.cache_read_tokens += part.cache_read_tokens
    total.cache_write_tokens += part.cache_write_tokens
    total.web_searches += part.web_searches
    total.seconds += part.seconds


def _collect_citations(content: list, usage: Usage) -> SearchResult:
    """Turn the response blocks into notes with [n] markers and a numbered source list.

    Claude attaches `citations` to the text blocks that rely on a search result. We number
    each distinct URL once, so a later step can say which source backs which claim."""
    sources: list[Source] = []
    index: dict[str, int] = {}
    errors: list[str] = []
    parts: list[str] = []
    for block in content:
        if block.type == "web_search_tool_result" and not isinstance(block.content, list):
            # A failed search comes back as an error object, not an exception.
            errors.append(getattr(block.content, "error_code", "unknown_error"))
        if block.type != "text":
            continue
        marks = []
        for c in getattr(block, "citations", None) or []:
            if getattr(c, "type", "") != "web_search_result_location":
                continue
            if c.url not in index:
                sources.append(Source(c.url, c.title or "", c.cited_text))
                index[c.url] = len(sources)
            marks.append(f"[{index[c.url]}]")
        parts.append(block.text + "".join(dict.fromkeys(marks)))
    return SearchResult(text="".join(parts).strip(), sources=sources, usage=usage, errors=errors)


def _check_stop(response) -> None:
    if response.stop_reason == "refusal":
        raise RuntimeError("The model declined this request.")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("The answer was cut off (max_tokens). Raise the limit.")


class OllamaProvider:
    """A local model served by Ollama (https://ollama.com). Free, and data stays on the machine.

    Supports complete(), complete_json() (Ollama's `format` constrains the output to a JSON
    schema) and step() (Ollama's native `tools`). Not search(): web search is a Claude
    server tool, so the research, competitor and SEO agents need PROVIDER=anthropic.
    """

    name = "ollama"

    def __init__(self, settings: Settings):
        import httpx2

        self.http = httpx2.Client(base_url=settings.ollama_url, timeout=600)
        self.url = settings.ollama_url
        self.model = settings.ollama_model
        # Context window. Memory grows with it: 16k fits our longest prompt (~7k tokens)
        # with room for the answer, and still runs on an 8 GB laptop with a small model.
        self.num_ctx = settings.ollama_num_ctx
        # Thinking models (e.g. qwen3) reason before answering: better, but much slower.
        self.think = settings.ollama_think

    def _post(
        self, system: str, messages: list[Message], max_tokens: int, **extra
    ) -> tuple[dict, Usage]:
        import httpx2

        # In a tool loop an assistant turn is stored whole (content + tool_calls), as
        # Ollama returned it; plain turns are {"role", "content": str}.
        history = [m["content"] if isinstance(m["content"], dict) else m for m in messages]
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *history],
            "stream": False,
            "think": self.think,
            "options": {"temperature": 0, "num_ctx": self.num_ctx, "num_predict": max_tokens},
            **extra,
        }
        try:
            r = self.http.post("/api/chat", json=body)
        except httpx2.ConnectError as exc:
            raise RuntimeError(
                f"Ollama isn't running at {self.url}. Start the Ollama app (or `ollama serve`)."
            ) from exc
        if r.status_code == 404:
            raise RuntimeError(f"Model {self.model!r} isn't pulled. Run: ollama pull {self.model}")
        r.raise_for_status()
        data = r.json()
        usage = Usage(
            provider=self.name,
            model=self.model,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            seconds=round(data.get("total_duration", 0) / 1e9, 2),  # Ollama reports ns
        )
        message = data["message"]
        message["content"] = strip_thinking(message.get("content") or "")
        return message, usage

    def _chat(
        self, system: str, messages: list[Message], fmt: dict | None, max_tokens: int
    ) -> tuple[str, Usage]:
        # format: Ollama constrains the output to this JSON schema
        extra = {"format": fmt} if fmt else {}
        message, usage = self._post(system, messages, max_tokens, **extra)
        return message["content"], usage

    def step(
        self, system: str, messages: list[Message], tools: list[ToolSpec], max_tokens: int = 4000
    ) -> Step:
        message, usage = self._post(
            system,
            messages,
            max_tokens,
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ],
        )
        calls = [
            # Ollama gives tool calls no ids, so we number them.
            ToolCall(f"call_{i}", c["function"]["name"], _arguments(c["function"]))
            for i, c in enumerate(message.get("tool_calls") or [])
        ]
        return Step(
            text=message.get("content", ""),
            tool_calls=calls,
            stop_reason="tool_use" if calls else "end_turn",
            usage=usage,
            assistant_content=message,
        )

    def tool_result_messages(self, results: list[ToolResult]) -> list[Message]:
        return [{"role": "tool", "content": r.content, "tool_name": r.name} for r in results]

    def complete(self, system: str, messages: list[Message], max_tokens: int = 4000) -> Completion:
        text, usage = self._chat(system, messages, None, max_tokens)
        return Completion(text=text, usage=usage)

    def complete_json(
        self, system: str, messages: list[Message], schema: type[T], max_tokens: int = 4000
    ) -> Completion:
        from pydantic import ValidationError

        text, usage = self._chat(system, messages, schema.model_json_schema(), max_tokens)
        try:
            return Completion(text=text, usage=usage, parsed=schema.model_validate_json(text))
        except ValidationError as exc:
            # Small models occasionally break the schema (often a cut-off answer). One retry,
            # with the exact error, fixes most of these; a second failure is raised.
            retry = [
                *messages,
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": f"That JSON was invalid: {exc.errors()[:3]}. "
                    "Reply again with valid JSON matching the schema.",
                },
            ]
            text, second = self._chat(system, retry, schema.model_json_schema(), max_tokens)
            add_usage(usage, second)
            return Completion(text=text, usage=usage, parsed=schema.model_validate_json(text))

    def search(self, system: str, prompt: str, max_uses: int = 5) -> SearchResult:
        raise NotImplementedError("Web search needs PROVIDER=anthropic (Ollama has no search).")


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
# Google answers 429 (rate limit), 5xx (overloaded) and, under load, sometimes an empty 404.
GEMINI_RETRY = {404, 429, 500, 502, 503, 504}
# Our effort setting, as Gemini's thinking level.
GEMINI_THINKING = {"low": "low", "medium": "medium", "high": "high", "xhigh": "high", "max": "high"}


class GeminiProvider:
    """Google Gemini through its REST API (https://ai.google.dev/api), with GOOGLE_API_KEY.

    Plain HTTP instead of Google's SDK, like OllamaProvider: one dependency fewer, and every
    field we send is visible here. Supports all four methods; search() uses Google Search
    grounding, which the free tier may not include (then it fails with a quota error).
    """

    name = "gemini"

    def __init__(self, settings: Settings, retries: int = 4, backoff: float = 2.0):
        import httpx2

        key = api_key(settings, "gemini")
        if key is None:
            raise RuntimeError(
                "PROVIDER=gemini needs a key: add it in the panel (API & billing) or set "
                "GOOGLE_API_KEY in .env"
            )
        self.http = httpx2.Client(
            base_url=GEMINI_URL,
            headers={"x-goog-api-key": key},
            timeout=180,
        )
        self.model = settings.gemini_model
        self.thinking = GEMINI_THINKING[settings.effort]
        self.retries = retries
        self.backoff = backoff

    @staticmethod
    def _contents(messages: list[Message]) -> list[dict]:
        # Gemini calls the assistant "model". In a tool loop the model's turn and the tool
        # results are stored as Gemini content objects already (a dict), so they pass as-is.
        return [
            m["content"]
            if isinstance(m["content"], dict)
            else {
                "role": "model" if m["role"] == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
        ]

    def _post(
        self,
        system: str,
        messages: list[Message],
        max_tokens: int,
        tools: list[dict] | None = None,
        **config,
    ) -> tuple[dict, Usage]:
        import time

        import httpx2

        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages),
            "generationConfig": {
                "maxOutputTokens": max_tokens,
                "thinkingConfig": {"thinkingLevel": self.thinking},
                **config,
            },
        }
        if tools:
            body["tools"] = tools
        for attempt in range(self.retries + 1):
            started = time.monotonic()
            try:
                r = self.http.post(f"/models/{self.model}:generateContent", json=body)
            except httpx2.TimeoutException:
                if attempt == self.retries:
                    raise RuntimeError(f"Gemini ({self.model}) did not answer in time.") from None
            else:
                if r.status_code == 200:
                    break
                if r.status_code not in GEMINI_RETRY or attempt == self.retries:
                    raise RuntimeError(f"Gemini error {r.status_code}: {_gemini_error(r)}")
            time.sleep(self.backoff * 2**attempt)  # 2, 4, 8, 16 s
        data = r.json()
        if not data.get("candidates"):
            reason = data.get("promptFeedback", {}).get("blockReason", "no answer")
            raise RuntimeError(f"Gemini returned nothing ({reason}).")
        candidate = data["candidates"][0]
        finish = candidate.get("finishReason", "STOP")
        if finish == "MAX_TOKENS":
            raise RuntimeError("The answer was cut off (max_tokens). Raise the limit.")
        if finish in {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"}:
            raise RuntimeError(f"The model declined this request ({finish}).")
        u = data.get("usageMetadata", {})
        usage = Usage(
            provider=self.name,
            model=self.model,
            input_tokens=u.get("promptTokenCount", 0),
            # Thinking tokens are billed as output, so they count as output here.
            output_tokens=u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0),
            cache_read_tokens=u.get("cachedContentTokenCount", 0),
            # Gemini doesn't report its own timing: this is the successful call's wall time.
            seconds=round(time.monotonic() - started, 2),
        )
        return candidate, usage

    @staticmethod
    def _text(content: dict) -> str:
        # Parts marked "thought" are the model's reasoning summary, not the answer.
        return "".join(
            p.get("text", "") for p in content.get("parts", []) if not p.get("thought")
        ).strip()

    def complete(self, system: str, messages: list[Message], max_tokens: int = 4000) -> Completion:
        candidate, usage = self._post(system, messages, max_tokens)
        return Completion(text=self._text(candidate.get("content", {})), usage=usage)

    def complete_json(
        self, system: str, messages: list[Message], schema: type[T], max_tokens: int = 4000
    ) -> Completion:
        from pydantic import ValidationError

        # responseJsonSchema takes a full JSON Schema ($defs and $ref included), so the
        # Pydantic schema goes in unchanged and Gemini constrains its output to it.
        fmt = {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema.model_json_schema(),
        }
        candidate, usage = self._post(system, messages, max_tokens, **fmt)
        text = self._text(candidate.get("content", {}))
        try:
            return Completion(text=text, usage=usage, parsed=schema.model_validate_json(text))
        except ValidationError as exc:
            # Same one-retry-with-the-error as Ollama: a second failure is raised.
            retry = [
                *messages,
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": f"That JSON was invalid: {exc.errors()[:3]}. "
                    "Reply again with valid JSON matching the schema.",
                },
            ]
            candidate, second = self._post(system, retry, max_tokens, **fmt)
            add_usage(usage, second)
            text = self._text(candidate.get("content", {}))
            return Completion(text=text, usage=usage, parsed=schema.model_validate_json(text))

    def step(
        self, system: str, messages: list[Message], tools: list[ToolSpec], max_tokens: int = 4000
    ) -> Step:
        declarations = [
            # parametersJsonSchema (not "parameters") accepts standard JSON Schema as is.
            {"name": t.name, "description": t.description, "parametersJsonSchema": t.input_schema}
            for t in tools
        ]
        candidate, usage = self._post(
            system, messages, max_tokens, tools=[{"functionDeclarations": declarations}]
        )
        content = candidate.get("content") or {"role": "model", "parts": []}
        calls = [
            ToolCall(
                p["functionCall"].get("id") or f"call_{i}",
                p["functionCall"]["name"],
                dict(p["functionCall"].get("args") or {}),
            )
            for i, p in enumerate(content.get("parts", []))
            if "functionCall" in p
        ]
        return Step(
            text=self._text(content),
            tool_calls=calls,
            stop_reason="tool_use" if calls else "end_turn",
            usage=usage,
            # Stored whole: Gemini needs its parts back unchanged, thoughtSignature included,
            # or it rejects the next turn of the loop.
            assistant_content=content,
        )

    def tool_result_messages(self, results: list[ToolResult]) -> list[Message]:
        # All results in ONE user turn, each matched to its call by id (and name).
        parts = [
            {
                "functionResponse": {
                    "id": r.call_id,
                    "name": r.name,
                    "response": {"error": r.content} if r.is_error else {"result": r.content},
                }
            }
            for r in results
        ]
        return [{"role": "user", "content": {"role": "user", "parts": parts}}]

    def search(self, system: str, prompt: str, max_uses: int = 5) -> SearchResult:
        # Google Search grounding: like Claude's web search, Google runs the searches inside
        # one call. There is no max_uses knob; the model decides how many queries to run.
        candidate, usage = self._post(
            system,
            [{"role": "user", "content": prompt}],
            8000,
            tools=[{"google_search": {}}],
        )
        meta = candidate.get("groundingMetadata", {})
        usage.web_searches = len(meta.get("webSearchQueries", []))
        return gemini_citations(self._text(candidate.get("content", {})), meta, usage)


def gemini_citations(text: str, meta: dict, usage: Usage) -> SearchResult:
    """Put [n] markers after each grounded passage, numbering each distinct URL once.

    groundingSupports say which part of the answer (a character range) rests on which
    groundingChunks (the web pages), like Claude's citations on text blocks."""
    chunks = meta.get("groundingChunks", [])
    sources: list[Source] = []
    index: dict[str, int] = {}
    inserts: list[tuple[int, str]] = []
    for support in meta.get("groundingSupports", []):
        marks = []
        for i in support.get("groundingChunkIndices", []):
            web = chunks[i].get("web", {}) if i < len(chunks) else {}
            url = web.get("uri")
            if not url:
                continue
            if url not in index:
                sources.append(
                    Source(url, web.get("title", ""), support["segment"].get("text", ""))
                )
                index[url] = len(sources)
            marks.append(f"[{index[url]}]")
        if marks:
            inserts.append((support["segment"].get("endIndex", 0), "".join(dict.fromkeys(marks))))
    # endIndex counts bytes of UTF-8 text. Insert from the end so earlier offsets stay valid.
    raw = text.encode()
    for end, mark in sorted(inserts, reverse=True):
        raw = raw[:end] + mark.encode() + raw[end:]
    return SearchResult(text=raw.decode(errors="ignore").strip(), sources=sources, usage=usage)


def _gemini_error(response) -> str:
    try:
        return response.json()["error"]["message"][:300]
    except Exception:
        return response.text[:300] or "(empty response)"


def strip_thinking(text: str) -> str:
    """Remove a <think>...</think> block that some local models put before the answer."""
    import re

    return re.sub(r"(?s)^\s*<think>.*?</think>\s*", "", text)


def _arguments(function: dict) -> dict:
    args = function.get("arguments") or {}
    if isinstance(args, str):  # some models send the arguments as a JSON string
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    return args if isinstance(args, dict) else {}


@dataclass
class FakeProvider:
    """Answers from a function you supply. For tests: no network, no cost, repeatable."""

    reply: Callable[[str, list[Message]], str]
    # For search(): prompt -> (notes, sources). The default finds nothing.
    search_reply: Callable[[str], tuple[str, list[Source]]] = lambda prompt: ("", [])
    # For step(): messages -> (text, [(tool name, input), ...]). The default ends the turn.
    step_reply: Callable[[list[Message]], tuple[str, list[tuple[str, dict]]]] = lambda m: ("", [])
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

    def search(self, system: str, prompt: str, max_uses: int = 5) -> SearchResult:
        self.calls.append((system, [{"role": "user", "content": prompt}]))
        text, sources = self.search_reply(prompt)
        usage = Usage(self.name, self.model, len(system) // 4, 10, web_searches=1)
        return SearchResult(text=text, sources=list(sources), usage=usage)

    def step(
        self, system: str, messages: list[Message], tools: list[ToolSpec], max_tokens: int = 4000
    ) -> Step:
        self.calls.append((system, messages))
        text, wanted = self.step_reply(messages)
        n = len(self.calls)
        calls = [ToolCall(f"call_{n}_{i}", name, args) for i, (name, args) in enumerate(wanted)]
        content = [{"type": "text", "text": text}] if text else []
        content += [
            {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls
        ]
        return Step(
            text=text,
            tool_calls=calls,
            stop_reason="tool_use" if calls else "end_turn",
            usage=Usage(self.name, self.model, len(system) // 4, 10),
            assistant_content=content,
        )

    def tool_result_messages(self, results: list[ToolResult]) -> list[Message]:
        return claude_tool_results(results)


OFFLINE_TEXT = "(offline: PROVIDER=fake, no model was called)"


def placeholder(annotation: Any) -> Any:
    """The simplest value that fits a type: the first choice of a Literal, one item in a list
    of models, empty for other lists, a clearly-marked text for strings."""
    import types
    import typing

    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin is typing.Literal:
        return args[0]
    if origin in (typing.Union, types.UnionType):
        return placeholder(next(a for a in args if a is not type(None)))
    if origin is list:
        item = args[0] if args else str
        is_model = isinstance(item, type) and issubclass(item, BaseModel)
        return [placeholder(item)] if is_model else []
    if origin is dict:
        return {}
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return {name: placeholder(f.annotation) for name, f in annotation.model_fields.items()}
    if annotation is bool:
        return False
    if annotation in (int, float):
        return 0
    return OFFLINE_TEXT


class OfflineProvider(FakeProvider):
    """PROVIDER=fake: every agent runs end to end with schema-valid placeholders. For
    clicking through the panel or a public demo with no key, no network and no cost."""

    def __init__(self) -> None:
        super().__init__(
            reply=lambda _system, _messages: OFFLINE_TEXT,
            step_reply=lambda _messages: (OFFLINE_TEXT, []),
        )

    def complete_json(
        self, system: str, messages: list[Message], schema: type[T], max_tokens: int = 4000
    ) -> Completion:
        completion = self.complete(system, messages, max_tokens)
        completion.parsed = schema.model_validate(placeholder(schema))
        completion.text = completion.parsed.model_dump_json()
        return completion


def get_provider(settings: Settings) -> LLMProvider:
    """The configured provider, wrapped in the BudgetGuard (engine/budget.py): the monthly
    limit is checked before every call, wherever the call comes from."""
    from engine.budget import guarded  # budget -> panel settings -> config: no cycle

    return guarded(raw_provider(settings), settings)  # type: ignore[return-value]


def raw_provider(settings: Settings) -> LLMProvider:
    """The back end itself, without the guard. Use get_provider() unless you are testing."""
    if settings.provider == "anthropic":
        return AnthropicProvider(settings)
    if settings.provider == "ollama":
        return OllamaProvider(settings)
    if settings.provider == "gemini":
        return GeminiProvider(settings)
    if settings.provider == "fake":
        return OfflineProvider()
    raise ValueError(
        f"Unknown PROVIDER {settings.provider!r}. Use anthropic, gemini, ollama or fake."
    )
