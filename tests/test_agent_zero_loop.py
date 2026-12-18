from types import SimpleNamespace as NS

from engine.agents.agent_zero_loop import TOOLS, AgentZeroLoop, LoopRouter
from engine.agents.brand_check import BrandChecker
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.evals import run_router_eval
from engine.llm import AnthropicProvider, FakeProvider, OllamaProvider, ToolResult

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")


def call(agent, goal="do it", context=""):
    return (f"{agent}_agent", {"goal": goal, "constraints": [], "context": context})


def loop_with(script) -> tuple[AgentZeroLoop, FakeProvider]:
    """script: one (text, tool calls) answer per step, in order."""
    turns = list(script)
    fake = FakeProvider(reply=lambda s, m: "", step_reply=lambda m: turns.pop(0))
    return AgentZeroLoop(BRAND, fake, checker=BrandChecker(BRAND)), fake


def tool_result_messages(fake: FakeProvider) -> list:
    last = fake.calls[-1][1]
    return [m for m in last if m["role"] == "user" and isinstance(m["content"], list)]


def test_brand_question_is_answered_without_tools():
    loop, fake = loop_with([("We make candles.", [])])
    reply = loop.handle("What do we make?")
    assert reply.kind == "answer" and reply.text == "We make candles." and reply.steps == 1


def test_chain_reads_each_result_before_the_next_call():
    loop, fake = loop_with(
        [
            ("", [call("research", "profile the gallery")]),
            ("", [call("crm", "draft a note", context="from research: likes candles")]),
            ("Done: a note is ready.", []),
        ]
    )
    reply = loop.handle("Research the gallery, then draft a note")
    assert [a for a, _ in reply.calls] == ["research", "crm"] and reply.kind == "route"
    assert reply.steps == 3
    # the crm agent saw research's output, passed by code
    assert "t1:research" in reply.results[1].output["text"]
    # only the client-facing output (crm) was brand-checked
    assert list(reply.checks) == ["t2"]
    # the model saw the brand verdict inside the tool result
    results_text = tool_result_messages(fake)[-1]["content"][0]["content"]
    assert "[brand check:" in results_text


def test_parallel_calls_come_back_in_one_message():
    loop, fake = loop_with(
        [("", [call("seo", "keywords"), call("competitor", "rivals")]), ("Both done.", [])]
    )
    loop.handle("SEO and competitors, please")
    messages = tool_result_messages(fake)
    assert len(messages) == 1  # ONE user message ...
    blocks = messages[0]["content"]
    assert [b["type"] for b in blocks] == ["tool_result", "tool_result"]  # ... with both
    ids = {b["tool_use_id"] for b in blocks}
    sent = {b["id"] for b in fake.calls[-1][1][1]["content"] if b["type"] == "tool_use"}
    assert ids == sent  # every result matches a call


def test_vague_request_asks_the_owner():
    loop, _ = loop_with([("", [("ask_owner", {"question": "For which channel?"})])])
    reply = loop.handle("Do something for next week")
    assert reply.kind == "clarify" and reply.text == "For which channel?" and not reply.calls


def test_the_loop_always_stops_at_the_step_limit():
    fake = FakeProvider(reply=lambda s, m: "", step_reply=lambda m: ("", [call("seo")]))
    loop = AgentZeroLoop(BRAND, fake, max_steps=4)
    reply = loop.handle("Never-ending")
    assert reply.kind == "limit" and reply.steps == 4 and len(fake.calls) == 4
    assert "limit" in reply.text


def test_unknown_tool_and_failing_agent_become_error_results():
    class Broken:
        def run(self, task):
            raise ValueError("boom")

    loop, fake = loop_with([("", [("nope_agent", {}), call("seo")]), ("Sorry.", [])])
    loop.agents["seo"] = Broken()
    reply = loop.handle("x")
    blocks = tool_result_messages(fake)[0]["content"]
    assert all(b["is_error"] for b in blocks) and "boom" in blocks[1]["content"]
    assert reply.kind == "answer"  # nothing succeeded, and the loop still ended cleanly


def test_tool_schemas_are_strict():
    for tool in TOOLS:
        schema = tool.input_schema
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
    assert [t.name for t in TOOLS][-1] == "ask_owner"


def test_loop_can_be_scored_with_the_router_eval():
    script = {
        "Write an Instagram caption for our new candle.": [
            ("", [call("content", "a caption")]),
            ("Here it is.", []),
        ],
    }
    state = {}

    def step_reply(messages):
        request = messages[0]["content"]
        turns = state.setdefault(request, list(script.get(request, [("An answer.", [])])))
        return turns.pop(0)

    fake = FakeProvider(reply=lambda s, m: "", step_reply=step_reply)
    results = run_router_eval(
        LoopRouter(AgentZeroLoop(BRAND, fake)), BRAND.path / "evals" / "router-requests.yaml"
    )
    assert [r.got for r in results] == ["content", "answer"] and all(r.passed for r in results)


# --- provider formats, with fake clients (no network) ---
def test_anthropic_step_uses_strict_tools_auto_choice_and_returns_content_unchanged():
    content = [
        NS(type="text", text="Let me check."),
        NS(type="tool_use", id="tu_1", name="seo_agent", input={"goal": "g"}),
    ]
    usage = NS(
        input_tokens=5,
        output_tokens=5,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
        server_tool_use=None,
    )
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        return NS(stop_reason="tool_use", content=content, usage=usage)

    p = AnthropicProvider.__new__(AnthropicProvider)
    p.client, p.model, p.effort = NS(messages=NS(create=create)), "claude-haiku-5-5", "low"
    step = p.step("sys", [{"role": "user", "content": "hi"}], TOOLS[:1])
    assert sent["tool_choice"] == {"type": "auto"} and sent["tools"][0]["strict"] is True
    assert step.tool_calls[0].id == "tu_1" and step.assistant_content is content
    msgs = p.tool_result_messages(
        [ToolResult("tu_1", "seo_agent", "ok"), ToolResult("tu_2", "x", "e", True)]
    )
    assert len(msgs) == 1 and len(msgs[0]["content"]) == 2


def test_ollama_step_parses_tool_calls_and_replays_its_own_messages():
    sent = {}
    reply = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"function": {"name": "seo_agent", "arguments": {"goal": "g"}}}],
    }

    class Http:
        def post(self, path, json):
            sent.update(json)
            return NS(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {"message": reply, "prompt_eval_count": 3, "eval_count": 2},
            )

    p = OllamaProvider.__new__(OllamaProvider)
    p.http, p.model, p.url, p.num_ctx, p.think = Http(), "qwen3:8b", "http://x", 16384, False
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": reply}]
    step = p.step("sys", history, TOOLS[:1])
    assert step.tool_calls[0].name == "seo_agent" and step.stop_reason == "tool_use"
    assert sent["messages"][2] is reply  # the stored assistant turn is sent back whole
    assert sent["tools"][0]["function"]["parameters"] == TOOLS[0].input_schema
    assert p.tool_result_messages([ToolResult("call_0", "seo_agent", "ok")])[0]["role"] == "tool"
