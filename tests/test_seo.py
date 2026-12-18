import json
import shutil

import pytest

from engine.agents.brand_check import BrandChecker
from engine.agents.content import ContentAgent
from engine.agents.seo import META_MAX, TITLE_MAX, SEOAgent, content_task
from engine.agents.specialists import CLIENT_FACING, get_agents
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.contracts import Task
from engine.discovery import DEFAULT_BANNED, DiscoveryBoundary, load_boundary
from engine.llm import FakeProvider, Source

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")
URL = "https://guide.example/slow-wax"
T_OK = [
    "Slow-poured candles for quiet evenings",
    "How natural wax burns",
    "The craft of a slow pour",
]
M_OK = [
    "Why we pour slowly, and what it changes in the way a candle burns through an evening.",
    "A short guide to natural wax: how it is poured, how it settles, how it burns.",
    "Inside a small studio where each candle takes its time.",
]


def plan(titles=T_OK, metas=M_OK, within=True, **extra):
    out = {
        "topic": "slow candle making",
        "within_boundary": within,
        "boundary_reason": "Fits the craft topics." if within else "Off brand.",
        "search_intent": "People want to learn how candles are made.",
        "evidence": [{"claim": "Guides rank first.", "source_urls": [URL]}],
        "content_opportunities": ["Few pages explain slow pouring."],
        "brand_angle": "Patience as craft.",
        "content_structure": ["Why slow", "The pour", "The burn"],
        "titles": titles,
        "meta_descriptions": metas,
        "content_brief": "A calm article on slow pouring for curious readers.",
    }
    out.update(extra)
    return json.dumps(out)


def fake(first, revision=None):
    def reply(system, messages):
        if "<problems>" in messages[-1]["content"]:
            return json.dumps(revision or {"titles": T_OK, "meta_descriptions": M_OK})
        return first

    return FakeProvider(
        reply=reply,
        search_reply=lambda p: ("Guides on candle making rank first [1].", [Source(URL, "Guide")]),
    )


def agent(provider, brand=BRAND):
    return SEOAgent(brand, provider, BrandChecker(brand), use_llm_check=False)


def run(provider, topic="slow candle making", brand=BRAND):
    return agent(provider, brand).run(Task(task_id="s", agent="seo", goal=topic))


def test_plan_with_sourced_intent_and_a_content_task():
    out = run(fake(plan())).output
    assert out["within_boundary"] and out["evidence"][0]["source_urls"] == [URL]
    assert out["titles"] == T_OK and out["meta_descriptions"] == M_OK
    assert out["content_task"]["goal"].startswith("A calm article")
    assert out["brand_check"]["passed"]


def test_off_limits_topic_is_refused_before_any_cost():
    p = fake(plan())
    result = run(p, topic="cheap candles near me")
    assert (
        result.output["within_boundary"] is False
        and "cheap candles" in result.output["boundary_reason"]
    )
    assert p.calls == [] and result.usages == []  # no search, no model call
    assert result.output["brand_check"] is None and content_task(result) is None


def test_model_can_judge_a_topic_outside_the_boundary():
    out = run(fake(plan(within=False))).output
    assert out["within_boundary"] is False and out["content_task"] is None


def test_long_or_banned_titles_get_one_revision_and_failures_are_dropped():
    bad_titles = ["The best slow candles", "x" * TITLE_MAX, "Natural wax"]
    bad_metas = [
        "Our candles at a discount price this week only.",
        "m" * META_MAX,
        "A quiet guide.",
    ]
    p = fake(
        plan(titles=bad_titles, metas=bad_metas),
        revision={"titles": ["The craft of a slow pour"], "meta_descriptions": ["Best deal!"]},
    )
    out = run(p).output
    revision_prompt = p.calls[-1][1][-1]["content"]
    assert (
        'banned term "best"' in revision_prompt and f"must be under {TITLE_MAX}" in revision_prompt
    )
    assert "The best slow candles" not in out["titles"] and "x" * TITLE_MAX not in out["titles"]
    assert out["titles"] == ["The craft of a slow pour", "Natural wax"]
    assert out["meta_descriptions"] == ["A quiet guide."]  # "Best deal!" was dropped too
    assert all(len(t) < TITLE_MAX for t in out["titles"])
    assert all(len(m) < META_MAX for m in out["meta_descriptions"])


def test_titles_and_metas_are_judged_in_one_batch():
    seen = []

    class Spy(BrandChecker):
        def check(self, text, use_llm=True):
            if use_llm:
                seen.append(text)
            return super().check(text, use_llm=False)

    SEOAgent(BRAND, fake(plan()), Spy(BRAND)).run(Task(task_id="s", agent="seo", goal="slow wax"))
    assert len(seen) == 1 and all(t in seen[0] for t in T_OK + M_OK)


def test_the_chain_into_the_content_agent():
    seo = run(fake(plan()))
    task = content_task(seo)
    assert task.agent == "content" and task.context["platform"] == "website"
    assert "Section: The pour" in task.constraints

    drafts = json.dumps(
        {"drafts": [{"text": "Wax settles slowly.", "rationale": "r"}], "open_questions": []}
    )
    writer_model = FakeProvider(reply=lambda s, m: drafts)
    written = ContentAgent(BRAND, writer_model, BrandChecker(BRAND), False).run(task)
    sent = writer_model.calls[0][1][-1]["content"]
    assert "A calm article on slow pouring" in sent and "Section: Why slow" in sent
    assert written.output["text"] == "Wax settles slowly."


def test_boundary_is_in_the_prompt_and_the_search_sees_no_knowledge():
    p = fake(plan())
    a = agent(p)
    a.run(Task(task_id="s", agent="seo", goal="slow candle making"))
    assert "candle discount" in a.system and "Never use these words" in a.system
    assert "slow-poured candles" not in p.calls[0][0]  # search step: no knowledge base


def test_default_boundary_when_the_brand_has_none(tmp_path):
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    (tmp_path / "b" / "discovery.yaml").unlink()
    brand = load_brand(tmp_path / "b")
    boundary = load_boundary(brand)
    assert boundary.is_default and boundary.banned_terms == DEFAULT_BANNED
    assert "Note: the brand has no discovery.yaml" in run(fake(plan()), brand=brand).output["text"]


@pytest.mark.parametrize(
    ("text", "banned"),
    [("The best wax", ["best"]), ("Bestow a quiet hour", []), ("Top 10 candles", ["top 10"])],
)
def test_banned_terms_match_whole_words(text, banned):
    assert DiscoveryBoundary(banned_terms=["best", "top 10"]).banned_in(text) == banned


def test_seo_is_client_facing_and_real_when_a_model_is_given():
    assert "seo" in CLIENT_FACING
    assert isinstance(get_agents(BRAND, FakeProvider(reply=lambda s, m: ""))["seo"], SEOAgent)
