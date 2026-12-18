"""GeminiProvider with a fake HTTP client: no network, no cost."""

from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel

from engine.agents.agent_zero_loop import TOOLS
from engine.llm import GeminiProvider, ToolResult, Usage, gemini_citations


class Http:
    """Answers each POST with the next (status, json) pair and records the bodies."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def post(self, path, json):
        self.sent.append((path, json))
        status, data = self.replies.pop(0)
        return NS(status_code=status, json=lambda: data, text="")


def ok(parts, finish="STOP", **extra):
    return 200, {
        "candidates": [
            {"content": {"role": "model", "parts": parts}, "finishReason": finish, **extra}
        ],
        "usageMetadata": {
            "promptTokenCount": 7,
            "candidatesTokenCount": 3,
            "thoughtsTokenCount": 2,
        },
    }


def provider(*replies) -> GeminiProvider:
    p = GeminiProvider.__new__(GeminiProvider)
    p.http, p.model, p.thinking, p.retries, p.backoff = Http(*replies), "gemini-x", "low", 2, 0
    return p


def test_complete_sends_system_and_roles_and_counts_thinking_as_output():
    p = provider(ok([{"text": "thinking...", "thought": True}, {"text": "Hello"}]))
    c = p.complete(
        "sys", [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "a"}]
    )
    assert c.text == "Hello"
    assert (c.usage.input_tokens, c.usage.output_tokens) == (7, 5)
    path, body = p.http.sent[0]
    assert path == "/models/gemini-x:generateContent"
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"
    assert [m["role"] for m in body["contents"]] == ["user", "model"]
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}


def test_complete_json_passes_the_schema_and_retries_once():
    class Person(BaseModel):
        name: str

    p = provider(ok([{"text": "{}"}]), ok([{"text": '{"name": "A"}'}]))
    c = p.complete_json("sys", [{"role": "user", "content": "x"}], Person)
    assert c.parsed == Person(name="A")
    cfg = p.http.sent[0][1]["generationConfig"]
    assert cfg["responseJsonSchema"] == Person.model_json_schema()


def test_overload_is_retried_and_other_errors_are_raised():
    p = provider((503, {}), ok([{"text": "ok"}]))
    assert p.complete("s", [{"role": "user", "content": "x"}]).text == "ok"
    p = provider((400, {"error": {"message": "bad request"}}))
    with pytest.raises(RuntimeError, match="400: bad request"):
        p.complete("s", [{"role": "user", "content": "x"}])


def test_cut_off_and_blocked_answers_raise():
    with pytest.raises(RuntimeError, match="cut off"):
        provider(ok([], "MAX_TOKENS")).complete("s", [{"role": "user", "content": "x"}])
    with pytest.raises(RuntimeError, match="declined"):
        provider(ok([], "SAFETY")).complete("s", [{"role": "user", "content": "x"}])


def test_step_parses_calls_and_replays_the_turn_with_its_signature():
    call = {"functionCall": {"id": "c1", "name": "seo_agent", "args": {"goal": "g"}}}
    p = provider(ok([{**call, "thoughtSignature": "SIG"}]), ok([{"text": "done"}]))
    step = p.step("sys", [{"role": "user", "content": "hi"}], TOOLS[:1])
    assert step.tool_calls[0].id == "c1" and step.stop_reason == "tool_use"
    decl = p.http.sent[0][1]["tools"][0]["functionDeclarations"][0]
    assert decl["parametersJsonSchema"] == TOOLS[0].input_schema

    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": step.assistant_content},
        *p.tool_result_messages([ToolResult("c1", "seo_agent", "report")]),
    ]
    assert p.step("sys", history, TOOLS[:1]).text == "done"
    sent = p.http.sent[1][1]["contents"]
    assert sent[1]["parts"][0]["thoughtSignature"] == "SIG"  # sent back unchanged
    reply = sent[2]["parts"][0]["functionResponse"]
    assert reply == {"id": "c1", "name": "seo_agent", "response": {"result": "report"}}


def test_citations_mark_grounded_passages_and_number_urls_once():
    text = "Founded in Paris. Known for candles."
    meta = {
        "webSearchQueries": ["q"],
        "groundingChunks": [
            {"web": {"uri": "https://a", "title": "A"}},
            {"web": {"uri": "https://b"}},
        ],
        "groundingSupports": [
            {
                "segment": {"endIndex": 17, "text": "Founded in Paris."},
                "groundingChunkIndices": [0],
            },
            {
                "segment": {"endIndex": 36, "text": "Known for candles."},
                "groundingChunkIndices": [1, 0],
            },
        ],
    }
    r = gemini_citations(text, meta, Usage("gemini", "m"))
    assert r.text == "Founded in Paris.[1] Known for candles.[2][1]"
    assert [s.url for s in r.sources] == ["https://a", "https://b"]
