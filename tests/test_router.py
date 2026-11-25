import json

from engine.agents.agent_zero import AgentZero
from engine.agents.brand_check import BrandChecker
from engine.agents.orchestrator import Orchestrator
from engine.agents.router import KeywordRouter, LLMRouter
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.evals import run_router_eval
from engine.llm import FakeProvider

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")


def plan_json(kind, agents=(), question=""):
    steps = [{"agent": a, "goal": f"do {a} work", "constraints": []} for a in agents]
    return json.dumps(
        {"kind": kind, "steps": steps, "clarifying_question": question, "reasoning": "test"}
    )


def orchestrator(plan: str, answer: str = "An answer.") -> Orchestrator:
    router = LLMRouter(BRAND, FakeProvider(reply=lambda s, m: plan))
    answerer = AgentZero(BRAND, FakeProvider(reply=lambda s, m: answer))
    return Orchestrator(answerer=answerer, router=router, checker=BrandChecker(BRAND))


def test_router_prompt_lists_agents_not_knowledge():
    router = LLMRouter(BRAND, FakeProvider(reply=lambda s, m: plan_json("answer")))
    assert "research:" in router.system and "crm:" in router.system
    assert "slow-poured" not in router.system  # knowledge is not needed to route


def test_brand_question_is_answered_directly():
    reply = orchestrator(plan_json("answer"), "We make candles.").handle("What do we make?")
    assert reply.kind == "answer" and reply.text == "We make candles."


def test_unclear_request_asks_a_question():
    reply = orchestrator(plan_json("clarify", question="For which channel?")).handle("Do stuff")
    assert reply.kind == "clarify" and reply.text == "For which channel?"


def test_chain_passes_results_forward_and_brand_checks_client_facing():
    reply = orchestrator(plan_json("route", ["research", "crm"])).handle("Research then write")
    assert [r.agent for r in reply.results] == ["research", "crm"]
    assert "t1:research" in reply.results[1].output["text"]  # crm saw research's output
    assert list(reply.checks) == ["t2"]  # only the client-facing crm output was checked


def test_router_eval_with_fake_model():
    plans = {"Write an Instagram caption for our new candle.": plan_json("route", ["content"])}
    fake = FakeProvider(reply=lambda s, m: plans.get(m[-1]["content"], plan_json("answer")))
    results = run_router_eval(LLMRouter(BRAND, fake), BRAND.path / "evals" / "router-requests.yaml")
    assert all(r.passed for r in results)


def test_keyword_baseline_routes_obvious_requests():
    assert [s.agent for s in KeywordRouter().plan("Write an Instagram caption").steps] == [
        "content"
    ]
