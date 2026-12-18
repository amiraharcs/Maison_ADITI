"""End-to-end workflows through Agent Zero's loop (S4-03), with scripted fake models.

Each test sends ONE request, as `engine loop "..."` would, and checks the chain of real
agents, the brand checks and the trace.
"""

import json
import shutil

import pytest

from engine import trace
from engine.agents.agent_zero_loop import AgentZeroLoop
from engine.agents.specialists import get_agents
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.llm import FakeProvider, Source

URL = "https://source.example/page"
GOOD_COPY = "A slow-poured candle for a quiet evening."


@pytest.fixture
def brand(tmp_path):
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    return load_brand(tmp_path / "b")


def finding(claim):
    return {"claim": claim, "source_urls": [URL]}


def agent_reply(system, messages):
    """One fake model for every agent, chosen by the agent's system prompt."""
    if system.startswith("You are the brand check"):
        return json.dumps(
            {
                "verdicts": [
                    {"id": v, "passed": True, "reason": "calm"} for v in ("V20", "V21", "V22")
                ],
                "fact_issues": [],
                "suggested_rewrite": "",
            }
        )
    if system.startswith("You are the SEO"):
        return json.dumps(
            {
                "topic": "slow wax",
                "within_boundary": True,
                "boundary_reason": "craft",
                "search_intent": "learn",
                "evidence": [finding("Guides rank.")],
                "content_opportunities": ["depth"],
                "brand_angle": "patience",
                "content_structure": ["Why slow", "The pour"],
                "titles": ["The craft of a slow pour"],
                "meta_descriptions": ["Why we pour slowly, and what it changes."],
                "content_brief": "A calm journal piece on slow pouring.",
            }
        )
    if system.startswith("You are the content agent"):
        return json.dumps({"drafts": [{"text": GOOD_COPY, "rationale": "r"}], "open_questions": []})
    if system.startswith("You are the competitor"):
        return json.dumps(
            {
                "subject": "Lumen House",
                "positioning": [finding("Sells widely.")],
                "messaging": [],
                "digital_activity": [finding("Posts daily.")],
                "content_patterns": [],
                "audience_approach": [],
                "opportunities": [],
                "implications": [
                    {
                        "point": "Stay slow.",
                        "knowledge_ids": ["positioning.one-line"],
                        "source_urls": [URL],
                    }
                ],
                "found_reliable_information": True,
            }
        )
    if system.startswith("You are the relationship agent"):
        return json.dumps(
            {
                "summary": "[CLIENT] received a candle.",
                "context": "Reads at night.",
                "next_action": "A short after-note.",
                "timing": "In a week.",
                "channel": "email",
                "draft_message": "Dear [CLIENT], thank you. We hope it keeps you company.",
                "cautions": [],
            }
        )
    if system.startswith("You are the research agent"):
        return json.dumps(
            {
                "summary": "A craft body.",
                "relevance": "Supports makers.",
                "background": [finding("It runs fairs.")],
                "connection": "Craft.",
                "next_step": "Meet.",
                "approach": "Briefly.",
                "confidence": "medium",
                "found_reliable_information": True,
            }
        )
    raise AssertionError(f"unexpected prompt: {system[:60]}")


def scripted(*turns):
    """Agent Zero's decisions, one per step: (text, [(tool, goal)])."""
    queue = list(turns)

    def step(messages):
        text, calls = queue.pop(0)
        return text, [
            (f"{a}_agent", {"goal": g, "constraints": [], "context": ""}) for a, g in calls
        ]

    return step


def run(brand, tmp_path, request, *turns):
    fake = FakeProvider(
        reply=agent_reply,
        step_reply=scripted(*turns),
        search_reply=lambda prompt: ("Notes [1].", [Source(URL, "Page")]),
    )
    loop = AgentZeroLoop(brand, fake, agents=get_agents(brand, fake), trace_dir=tmp_path / "runs")
    reply = loop.handle(request)
    rows = trace.read(tmp_path / "runs", reply.run_id)
    return reply, rows, fake


def tools_in(rows):
    return [r["agent"] for r in rows if r["type"] == "tool"]


def test_a_seo_brief_then_content_draft_then_brand_check(brand, tmp_path):
    reply, rows, fake = run(
        brand,
        tmp_path,
        "Write a journal piece about slow wax",
        ("", [("seo", "brief for slow wax")]),
        ("", [("content", "write the journal piece from the brief")]),
        ("A journal draft is ready.", []),
    )
    assert [a for a, _ in reply.calls] == ["seo", "content"] and reply.kind == "route"
    content = reply.results[1]
    assert content.output["text"] == GOOD_COPY
    # the SEO brief reached the content agent's prompt, passed by code as earlier results
    content_prompt = next(m for sy, m in fake.calls if sy.startswith("You are the content agent"))
    assert "A calm journal piece on slow pouring" in content_prompt[-1]["content"]
    assert reply.checks["t2"].passed  # the content draft was brand-checked
    assert tools_in(rows) == ["seo", "content"]
    assert [r["brand_score"] for r in rows if r["type"] == "tool"] == [100, 100]


def test_b_competitor_then_content_ideas(brand, tmp_path):
    reply, rows, fake = run(
        brand,
        tmp_path,
        "What is Lumen House doing online, and what should we do?",
        ("", [("competitor", "analyse Lumen House")]),
        ("", [("content", "three content ideas that follow the implications")]),
        ("Here is the report and three ideas.", []),
    )
    assert [a for a, _ in reply.calls] == ["competitor", "content"]
    ideas_prompt = next(m for s, m in fake.calls if s.startswith("You are the content agent"))
    assert "Stay slow." in ideas_prompt[-1]["content"]  # the report's implication reached content
    assert reply.checks["t2"].passed and "t1" not in reply.checks  # the report is internal
    saved = list((brand.path / "reports" / "competitors").glob("*.md"))
    assert len(saved) == 1  # kept for reuse (the growth report)


def test_c_crm_follow_up_on_fictional_data_then_brand_check(brand, tmp_path):
    reply, rows, fake = run(
        brand,
        tmp_path,
        "Prepare a follow-up for client C001",
        ("", [("crm", "follow-up for client C001")]),
        ("A draft is ready for you to review; nothing was sent.", []),
    )
    out = reply.results[0].output
    assert out["channel"] == "email" and out["sent"] is False
    assert out["draft_message"].startswith("Dear Nadia Whitlow")  # found by id, name restored
    assert reply.checks["t1"].passed
    crm_prompt = next(m for s, m in fake.calls if s.startswith("You are the relationship"))
    assert "Nadia" not in crm_prompt[-1]["content"]  # never sent to the model
    assert "Nadia" not in (tmp_path / "runs" / f"{reply.run_id}.jsonl").read_text()


def test_d_research_then_meeting_briefing(brand, tmp_path):
    briefing = "Briefing: who they are, why they matter, three talking points, sources."
    reply, rows, _ = run(
        brand,
        tmp_path,
        "Research the Crafts Council before my meeting",
        ("", [("research", "profile the Crafts Council")]),
        (briefing, []),
    )
    assert [a for a, _ in reply.calls] == ["research"] and reply.text == briefing
    assert reply.results[0].output["found_reliable_information"]
    assert rows[-1]["type"] == "reply" and rows[-1]["kind"] == "route"


def test_crm_with_an_unknown_client_asks_for_input(brand, tmp_path):
    reply, rows, _ = run(
        brand,
        tmp_path,
        "Prepare a follow-up for client Z999",
        ("", [("crm", "follow-up for client Z999")]),
        ("Which client did you mean?", []),
    )
    assert reply.results[0].status == "needs_input"
    assert [r["status"] for r in rows if r["type"] == "tool"] == ["needs_input"]


def test_trace_has_every_step_and_a_readable_timeline(brand, tmp_path):
    reply, rows, _ = run(
        brand,
        tmp_path,
        "Write a journal piece about slow wax",
        ("", [("seo", "brief")]),
        ("", [("content", "draft")]),
        ("Done.", []),
    )
    assert [r["type"] for r in rows] == [
        "request",
        "model",
        "tool",
        "model",
        "tool",
        "model",
        "reply",
    ]
    for r in rows:
        if r["type"] in ("model", "tool"):
            assert {"model", "input_tokens", "output_tokens", "cost_usd", "seconds"} <= set(r)
    assert GOOD_COPY not in json.dumps(rows)  # metadata only, never outputs
    text = trace.timeline(rows)
    assert "request   Write a journal piece" in text
    assert "seo" in text and "content" in text and "brand 100/100 pass" in text
    assert "reply     route after 3 step(s)" in text


def test_a_failing_agent_is_traced_and_the_run_still_ends(brand, tmp_path):
    # web search isn't available: the research agent fails, the loop reports it
    class NoSearch(FakeProvider):
        def search(self, system, prompt, max_uses=5):
            raise NotImplementedError("Web search needs PROVIDER=anthropic")

    fake = NoSearch(
        reply=agent_reply, step_reply=scripted(("", [("research", "x")]), ("Sorry.", []))
    )
    loop = AgentZeroLoop(brand, fake, agents=get_agents(brand, fake), trace_dir=tmp_path / "runs")
    reply = loop.handle("Research someone")
    rows = trace.read(tmp_path / "runs", reply.run_id)
    tool = next(r for r in rows if r["type"] == "tool")
    assert tool["status"] == "error" and "PROVIDER=anthropic" in tool["error"]
    assert reply.kind == "answer" and rows[-1]["type"] == "reply"


def test_trace_ids_are_safe_and_listable(tmp_path):
    t = trace.Trace(tmp_path)
    t.write("request", request="x")
    assert trace.recent(tmp_path) == [t.run_id]
    with pytest.raises(FileNotFoundError):
        trace.read(tmp_path, "../etc/passwd")
