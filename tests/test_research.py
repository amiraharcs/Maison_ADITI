import json
from types import SimpleNamespace as NS

from engine.agents.research import NOTHING_FOUND, ResearchAgent
from engine.agents.specialists import get_agents
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.contracts import Task
from engine.llm import AnthropicProvider, FakeProvider, Source, Usage, web_search_tool_type
from engine.usage import cost_usd

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")
URL_A, URL_B = "https://a.example/about", "https://b.example/news"


def structured(background, found=True):
    return json.dumps(
        {
            "summary": "A craft body.",
            "relevance": "Shares an interest in slow making.",
            "background": background,
            "connection": "Both value craft.",
            "next_step": "Attend a public talk.",
            "approach": "A short, personal note.",
            "confidence": "medium",
            "found_reliable_information": found,
        }
    )


SOURCES = (Source(URL_A, "A"), Source(URL_B, "B"))


def provider(background, sources=SOURCES) -> FakeProvider:
    return FakeProvider(
        reply=lambda s, m: structured(background),
        search_reply=lambda prompt: ("It supports makers [1]. It runs fairs [2].", list(sources)),
    )


def run(p: FakeProvider, goal="The Crafts Council"):
    return ResearchAgent(BRAND, p).run(Task(task_id="t1", agent="research", goal=goal))


# --- the agent ---
def test_two_steps_notes_then_structure():
    p = provider([{"claim": "It supports makers.", "source_urls": [URL_A]}])
    out = run(p).output
    assert len(p.calls) == 2  # search, then structure
    structure_prompt = p.calls[1][1][-1]["content"]
    assert "It supports makers [1]" in structure_prompt and URL_B in structure_prompt
    assert out["found_reliable_information"] and out["background"][0]["source_urls"] == [URL_A]
    assert "[1]" in out["text"] and URL_A in out["text"]


def test_search_step_never_sees_the_knowledge_base():
    p = provider([])
    run(p)
    search_system = p.calls[0][0]
    assert "slow-poured candles" not in search_system  # knowledge stays out of searches
    assert "public, professional information" in search_system


def test_claims_citing_unretrieved_sources_are_not_trusted():
    p = provider(
        [
            {"claim": "Real.", "source_urls": [URL_A]},
            {"claim": "Invented.", "source_urls": ["https://never-retrieved.example"]},
            {"claim": "No source.", "source_urls": []},
        ]
    )
    out = run(p).output
    assert [f["claim"] for f in out["background"]] == ["Real."]
    assert out["unverified"] == ["Invented.", "No source."]


def test_nothing_found_is_said_plainly_and_costs_one_call():
    p = FakeProvider(reply=lambda s, m: "unused")  # default search finds nothing
    result = run(p, "A made-up person")
    assert len(p.calls) == 1  # no second call when there is nothing to structure
    assert result.output["summary"] == NOTHING_FOUND
    assert not result.output["found_reliable_information"] and result.output["background"] == []


def test_all_claims_unverified_means_not_reliable():
    out = run(provider([{"claim": "Invented.", "source_urls": ["https://x.example"]}])).output
    assert not out["found_reliable_information"] and out["confidence"] == "low"


def test_max_searches_is_passed_to_the_provider():
    seen = {}

    class Spy(FakeProvider):
        def search(self, system, prompt, max_uses=5):
            seen["max_uses"] = max_uses
            return super().search(system, prompt, max_uses)

    ResearchAgent(BRAND, Spy(reply=lambda s, m: ""), max_searches=2).run(
        Task(task_id="t", agent="research", goal="x")
    )
    assert seen["max_uses"] == 2


def test_research_is_a_real_agent_when_a_model_is_given():
    assert isinstance(
        get_agents(BRAND, FakeProvider(reply=lambda s, m: ""))["research"], ResearchAgent
    )


# --- the Anthropic provider's search(), with a fake client (no network) ---
def usage(searches=1):
    return NS(
        input_tokens=100,
        output_tokens=20,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
        server_tool_use=NS(web_search_requests=searches),
    )


def text(t, *urls):
    cites = [
        NS(type="web_search_result_location", url=u, title=u[8:], cited_text="q") for u in urls
    ]
    return NS(type="text", text=t, citations=cites)


class FakeMessages:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)


def anthropic_with(responses, model="claude-haiku-5-5") -> AnthropicProvider:
    p = AnthropicProvider.__new__(AnthropicProvider)  # skip __init__: no API key needed
    p.client = NS(messages=FakeMessages(responses))
    p.model, p.effort = model, "low"
    return p


def test_pause_turn_is_resumed_and_citations_are_numbered():
    paused = NS(stop_reason="pause_turn", content=[text("First fact.", URL_A)], usage=usage())
    done = NS(
        stop_reason="end_turn",
        content=[
            NS(type="web_search_tool_result", content=NS(error_code="max_uses_exceeded")),
            text(" Second fact.", URL_B, URL_A),
        ],
        usage=usage(),
    )
    p = anthropic_with([paused, done])
    result = p.search("sys", "Research X", max_uses=3)

    second = p.client.messages.requests[1]
    assert [m["role"] for m in second["messages"]] == ["user", "assistant"]  # no "continue"
    assert second["tools"][0] == {
        "type": "web_search_20250305",
        "name": "web_search",
        "max_uses": 3,
    }
    assert result.text == "First fact.[1] Second fact.[2][1]"
    assert [s.url for s in result.sources] == [URL_A, URL_B]
    assert result.errors == ["max_uses_exceeded"]
    assert result.usage.web_searches == 2 and result.usage.input_tokens == 200


def test_tool_version_depends_on_the_model():
    assert web_search_tool_type("claude-haiku-5-5") == "web_search_20250305"
    assert web_search_tool_type("claude-sonnet-5-5") == "web_search_20260209"


def test_searches_are_priced():
    u = Usage("anthropic", "claude-haiku-5-5", 0, 0, web_searches=3)
    assert abs(cost_usd(u) - 0.03) < 1e-9
