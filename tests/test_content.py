import json
from pathlib import Path

from engine.agents.agent_zero import AgentZero
from engine.agents.base import LLMAgent
from engine.agents.brand_check import BrandChecker
from engine.agents.content import ContentAgent, detect_platform
from engine.agents.orchestrator import Orchestrator
from engine.agents.router import LLMRouter
from engine.agents.specialists import get_agents
from engine.brand import Brand, BrandConfig, load_brand
from engine.config import REPO_ROOT
from engine.contracts import Task
from engine.evals import run_content_eval
from engine.llm import FakeProvider

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")
GOOD = "A slow-poured candle for a quiet evening."
BAD = "Our most iconic candle."  # fails V01 (a block rule) in the example brand


def drafts_json(*texts: str) -> str:
    drafts = [{"text": t, "rationale": f"why {i}"} for i, t in enumerate(texts)]
    return json.dumps({"drafts": drafts, "open_questions": []})


def fake(first: str, revision: str = GOOD) -> FakeProvider:
    """Answers the drafting call with `first` and any revision call with `revision`."""

    def reply(system, messages):
        if "<failures>" in messages[-1]["content"]:
            return json.dumps({"text": revision, "rationale": "revised"})
        return first

    return FakeProvider(reply=reply)


def agent(provider: FakeProvider) -> ContentAgent:
    # A pattern-only checker: free and deterministic, ideal for tests.
    return ContentAgent(BRAND, provider, BrandChecker(BRAND), use_llm_check=False)


def task(goal="A caption for our candle.", **context) -> Task:
    return Task(task_id="t1", agent="content", goal=goal, context=context)


# --- knowledge slices and the shared base class ---
def two_area_brand() -> Brand:
    return Brand(
        config=BrandConfig(id="t", display_name="T"),
        path=Path("/nonexistent"),
        knowledge={},
        knowledge_text={"positioning": "POS", "audience": "AUD"},
    )


def test_knowledge_block_can_be_sliced():
    brand = two_area_brand()
    assert "AUD" in brand.knowledge_block() and "POS" in brand.knowledge_block()
    sliced = brand.knowledge_block(["positioning", "not-an-area"])
    assert "POS" in sliced and "AUD" not in sliced


def test_agent_prompt_has_all_layers_and_only_its_slice():
    class Probe(LLMAgent):
        name = "research"  # a template that needs only the base class's placeholders
        knowledge_areas = ("positioning",)

    a = Probe(two_area_brand(), FakeProvider(reply=lambda s, m: ""))
    assert "POS" in a.system and "AUD" not in a.system
    assert "(no brand-specific guidance)" in a.system  # no brands/<brand>/prompts/content.md

    real = ContentAgent(BRAND, FakeProvider(reply=lambda s, m: ""))
    assert "one clear image" in real.system  # from brands/example-brand/prompts/content.md
    assert "slow-poured candles" in real.system  # the knowledge slice


# --- the content agent ---
def test_returns_three_drafts_and_the_best_passing_one():
    result = agent(fake(drafts_json(BAD, GOOD, "A quiet candle."))).run(task())
    out = result.output
    assert result.status == "ok" and len(out["drafts"]) == 3
    assert out["brand_check"]["passed"] and out["text"] in {GOOD, "A quiet candle."}


def test_failing_draft_is_revised_once_with_the_exact_reasons():
    provider = fake(drafts_json(BAD, BAD, BAD))
    out = agent(provider).run(task()).output
    revisions = [m[-1]["content"] for _, m in provider.calls if "<failures>" in m[-1]["content"]]
    assert len(revisions) == 3  # one per failing draft
    assert all("V01" in r and "iconic" in r for r in revisions)  # the precise failure
    assert all(d["revised"] and d["passed"] and not d["first_pass"] for d in out["drafts"])


def test_revision_is_only_tried_once_and_a_worse_rewrite_is_dropped():
    provider = fake(drafts_json(BAD), revision="The most iconic candle ever!")  # worse
    out = agent(provider).run(task()).output
    assert len(provider.calls) == 2  # draft call + exactly one revision
    assert out["text"] == BAD and not out["drafts"][0]["revised"]
    assert not out["brand_check"]["passed"]  # flagged, not hidden


def test_platform_and_context_reach_the_prompt():
    provider = fake(drafts_json(GOOD))
    t = task("Our winter note.", previous_results={"t1:research": {"text": "a finding"}})
    t.constraints = ["newsletter, under 100 words"]
    agent(provider).run(t)
    user = provider.calls[0][1][-1]["content"]
    assert "newsletter:" in user and "under 100 words" in user and "a finding" in user


def test_platform_detection():
    assert detect_platform("Write an Instagram caption") == "instagram"
    assert detect_platform("ideas for reels") == "short-video"
    assert detect_platform("A line for a postcard") == "general"


def test_usage_of_every_call_is_reported():
    result = agent(fake(drafts_json(BAD, GOOD))).run(task())
    assert len(result.usages) == 2  # draft call + one revision (checks were pattern-only)


# --- wiring ---
def test_orchestrator_reuses_the_agents_own_brand_check():
    plan = json.dumps(
        {
            "kind": "route",
            "steps": [{"agent": "content", "goal": "a caption", "constraints": []}],
            "clarifying_question": "",
            "reasoning": "t",
        }
    )
    content = fake(drafts_json(GOOD))
    agents = get_agents()
    agents["content"] = agent(content)
    orch = Orchestrator(
        answerer=AgentZero(BRAND, FakeProvider(reply=lambda s, m: "")),
        router=LLMRouter(BRAND, FakeProvider(reply=lambda s, m: plan)),
        checker=BrandChecker(BRAND),
        agents=agents,
    )
    reply = orch.handle("Write a caption")
    assert reply.checks["t1"].passed and reply.results[0].output["text"] == GOOD
    assert len(content.calls) == 1  # no second round from the orchestrator


def test_get_agents_uses_the_real_content_agent_when_a_model_is_given():
    assert type(get_agents()["content"]).__name__ == "StubAgent"
    real = get_agents(BRAND, FakeProvider(reply=lambda s, m: ""))
    assert isinstance(real["content"], ContentAgent)
    # every specialist is now a real agent: no stubs left once a model is given
    assert not any(type(a).__name__ == "StubAgent" for a in real.values())


def test_content_eval_runs_the_brands_briefs():
    results = run_content_eval(
        agent(fake(drafts_json(GOOD, GOOD, GOOD))),
        BRAND.path / "evals" / "content-briefs.yaml",
    )
    assert len(results) == 8 and all(r.best_passed for r in results)
    assert results[0].platform == "instagram" and results[7].platform == "general"
