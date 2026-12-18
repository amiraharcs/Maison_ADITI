"""OllamaProvider behaviour with a fake HTTP client (default suite: no server needed)."""

import json
from types import SimpleNamespace as NS

import httpx2
import pytest
from pydantic import BaseModel

from engine.agents.agent_zero_loop import TOOLS
from engine.llm import OllamaProvider, strip_thinking


class Answer(BaseModel):
    verdict: bool
    reason: str


class Http:
    """Returns the queued replies in order and records every request body."""

    def __init__(self, *replies, status=200, error=None):
        self.replies, self.status, self.error, self.sent = list(replies), status, error, []

    def post(self, path, json):
        if self.error:
            raise self.error
        self.sent.append(json)
        message = self.replies.pop(0) if self.replies else {"role": "assistant", "content": ""}
        body = {
            "message": message,
            "prompt_eval_count": 7,
            "eval_count": 3,
            "total_duration": 2_500_000_000,
        }
        return NS(status_code=self.status, raise_for_status=lambda: None, json=lambda: body)


def provider(http, **kw) -> OllamaProvider:
    p = OllamaProvider.__new__(OllamaProvider)
    p.http, p.url, p.model = http, "http://localhost:11434", kw.get("model", "qwen3:8b")
    p.num_ctx, p.think = kw.get("num_ctx", 16384), kw.get("think", False)
    return p


def msg(content="", **extra):
    return {"role": "assistant", "content": content, **extra}


def test_structured_output_sends_the_schema_and_options():
    http = Http(msg(json.dumps({"verdict": True, "reason": "ok"})))
    c = provider(http, num_ctx=8192).complete_json(
        "sys", [{"role": "user", "content": "q"}], Answer, max_tokens=500
    )
    body = http.sent[0]
    assert body["format"] == Answer.model_json_schema()  # constrained decoding
    assert body["options"] == {"temperature": 0, "num_ctx": 8192, "num_predict": 500}
    assert body["think"] is False
    assert c.parsed.verdict is True and c.usage.seconds == 2.5


def test_invalid_json_gets_one_retry_with_the_error():
    http = Http(msg('{"verdict": "maybe"}'), msg(json.dumps({"verdict": False, "reason": "fixed"})))
    c = provider(http).complete_json("sys", [{"role": "user", "content": "q"}], Answer)
    assert c.parsed.reason == "fixed" and len(http.sent) == 2
    assert "That JSON was invalid" in http.sent[1]["messages"][-1]["content"]
    assert c.usage.input_tokens == 14  # both calls counted


def test_a_second_invalid_reply_is_raised():
    http = Http(msg("{}"), msg("{}"))
    with pytest.raises(Exception, match="validation error"):
        provider(http).complete_json("sys", [{"role": "user", "content": "q"}], Answer)


def test_thinking_text_is_stripped():
    assert strip_thinking("<think>\nhmm, let me see\n</think>\n\nThe answer.") == "The answer."
    assert strip_thinking("No thinking here.") == "No thinking here."
    http = Http(msg("<think>plan</think>Hello."))
    assert provider(http).complete("sys", [{"role": "user", "content": "hi"}]).text == "Hello."


def test_tool_arguments_given_as_a_json_string_are_parsed():
    call = {
        "function": {
            "name": "seo_agent",
            "arguments": '{"goal": "g", "constraints": [], "context": ""}',
        }
    }
    step = provider(Http(msg(tool_calls=[call]))).step(
        "sys", [{"role": "user", "content": "x"}], TOOLS
    )
    assert step.tool_calls[0].input["goal"] == "g"


def test_clear_errors_for_a_stopped_server_and_a_missing_model():
    down = Http(error=httpx2.ConnectError("refused"))
    with pytest.raises(RuntimeError, match="isn't running"):
        provider(down).complete("s", [{"role": "user", "content": "q"}])
    missing = Http(status=404)
    with pytest.raises(RuntimeError, match="ollama pull qwen3:8b"):
        provider(missing).complete("s", [{"role": "user", "content": "q"}])


def test_search_says_it_needs_claude():
    with pytest.raises(NotImplementedError, match="PROVIDER=anthropic"):
        provider(Http()).search("s", "q")
