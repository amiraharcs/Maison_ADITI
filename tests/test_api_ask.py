"""Part 2: POST /api/ask, the free-tier safety rule, and usage logging."""

import json

import pytest

from engine.api.routes import PAID_ONLY
from engine.costs import read_rows
from engine.llm import FakeProvider


def model(system, messages):
    """One fake model for every agent the orchestrator may call, chosen by its prompt."""
    text = messages[-1]["content"]
    if system.startswith("You are the router"):
        if "caption" in text:
            steps = [{"agent": "content", "goal": "a caption", "constraints": []}]
            return json.dumps(
                {"kind": "route", "steps": steps, "clarifying_question": "", "reasoning": "work"}
            )
        if text.endswith("?"):
            return json.dumps(
                {"kind": "answer", "steps": [], "clarifying_question": "", "reasoning": "a fact"}
            )
        return json.dumps(
            {"kind": "clarify", "steps": [], "clarifying_question": "Which one?", "reasoning": "?"}
        )
    if system.startswith("You are the content agent"):
        return json.dumps(
            {"drafts": [{"text": "A quiet candle.", "rationale": "r"}], "open_questions": []}
        )
    if system.startswith("You are the brand check"):
        verdicts = [{"id": v, "passed": True, "reason": "calm"} for v in ("V20", "V21", "V22")]
        return json.dumps({"verdicts": verdicts, "fact_issues": [], "suggested_rewrite": ""})
    return "Every candle cures for two weeks."


@pytest.fixture
def fake():
    return FakeProvider(reply=model)


def ask(client, message, route="auto", brand="example-brand"):
    return client.post("/api/ask", json={"brand": brand, "message": message, "route": route})


def test_a_brand_question_is_answered_by_agent_zero(make_client, fake):
    client = make_client(fake)
    r = ask(client, "How long do candles cure?")
    assert r.status_code == 200
    out = r.json()
    assert out["kind"] == "answer" and out["reply"] == "Every candle cures for two weeks."
    assert out["plan"] == {"reasoning": "a fact", "steps": []}
    assert [c["agent"] for c in out["calls"]] == ["agent_zero", "agent_zero"]  # router + answer
    assert out["calls"][0]["provider"] == "fake" and out["brand_check"] is None
    assert out["total_cost_usd"] == 0.0  # fake models are free


def test_work_is_routed_and_brand_checked(make_client, fake):
    out = ask(make_client(fake), "Write a caption").json()
    assert out["kind"] == "route"
    assert out["plan"]["steps"] == [{"agent": "content", "goal": "a caption", "constraints": []}]
    assert "A quiet candle." in out["reply"]
    check = out["brand_check"]
    assert check["passed"] and check["score"] == 100
    assert {"id", "text", "passed", "note"} == set(check["rules"][0])
    assert "content" in [c["agent"] for c in out["calls"]]


def test_an_answer_lists_no_steps_that_never_ran(make_client):
    # A router may fill in steps while choosing "answer"; the orchestrator ignores them.
    def sloppy(system, messages):
        if system.startswith("You are the router"):
            steps = [{"agent": "content", "goal": "x", "constraints": []}]
            return json.dumps(
                {"kind": "answer", "steps": steps, "clarifying_question": "", "reasoning": "r"}
            )
        return "An answer."

    out = ask(make_client(FakeProvider(reply=sloppy)), "Hello?").json()
    assert out["kind"] == "answer" and out["plan"]["steps"] == []


def test_clarify(make_client, fake):
    out = ask(make_client(fake), "do the thing").json()
    assert out["kind"] == "clarify" and out["reply"] == "Which one?"


def test_a_chosen_route_skips_the_router(make_client, fake):
    client = make_client(fake)
    out = ask(client, "Something warm for the evening", route="content").json()
    assert out["kind"] == "route" and out["plan"]["steps"][0]["agent"] == "content"
    assert "straight to the content agent" in out["plan"]["reasoning"]
    assert not any(system.startswith("You are the router") for system, _ in fake.calls)

    out = ask(client, "Tell me about the studio", route="agent_zero").json()
    assert out["kind"] == "answer" and out["calls"][0]["agent"] == "agent_zero"
    assert len(out["calls"]) == 1  # no routing call


def test_every_call_is_logged_with_brand_and_request(make_client, fake):
    client = make_client(fake)
    out = ask(client, "Write a caption").json()
    rows = read_rows(client.settings.usage_log)
    assert len(rows) == len(out["calls"])
    assert {r["brand"] for r in rows} == {"example-brand"}
    assert len({r["request"] for r in rows}) == 1  # one request id for the whole run
    summary = client.get("/api/usage/summary?brand=example-brand").json()
    assert summary["requests"] == 1 and summary["brand_check_pass_rate"] == 1.0
    assert summary["month_spend_usd"] == 0.0  # real data: free calls cost nothing


def test_private_brand_on_a_free_tier_is_refused(make_client, fake):
    client = make_client(fake, provider="gemini")
    r = ask(client, "How long do candles cure?", brand="private-house")
    assert r.status_code == 403 and r.json()["detail"] == PAID_ONLY
    assert fake.calls == []  # refused before any model was called
    assert read_rows(client.settings.usage_log) == []
    # the demo brand may use the free tier
    assert ask(client, "How long do candles cure?").status_code == 200


def test_the_live_provider_counts_too(make_client):
    # Settings say anthropic, but the provider object is a free one: still refused.
    free = FakeProvider(reply=model, name="gemini")
    r = ask(make_client(free), "Hello?", brand="private-house")
    assert r.status_code == 403


def test_private_brand_on_the_paid_provider_runs(make_client, fake):
    assert ask(make_client(fake), "Hello?", brand="private-house").status_code == 200


def test_bad_input_and_model_failures(make_client):
    def broken(system, messages):
        raise RuntimeError("Gemini error 503: overloaded")

    client = make_client(FakeProvider(reply=broken))
    r = ask(client, "Hello?")
    assert r.status_code == 502 and "overloaded" in r.json()["detail"]
    assert ask(client, "Hello?", route="nobody").status_code == 422
    assert ask(client, "", route="auto").status_code == 422
    assert ask(client, "Hello?", brand="nobody").status_code == 404
