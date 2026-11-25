from engine.agents.agent_zero import UNKNOWN_MARKER, AgentZero, build_system_prompt
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.evals import grade, run_qa
from engine.llm import FakeProvider, Usage
from engine.usage import cost_usd

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")


def test_system_prompt_is_built_from_brand_folder():
    prompt = build_system_prompt(BRAND)
    assert "Example Brand" in prompt  # from brands/example-brand/prompts/agent-zero.md
    assert "slow-poured candles" in prompt  # from the knowledge files
    assert UNKNOWN_MARKER in prompt  # the grounding rule


def test_system_prompt_is_identical_each_time():
    # Prompt caching needs byte-identical prefixes.
    assert build_system_prompt(BRAND) == build_system_prompt(BRAND)


def test_chat_keeps_history():
    fake = FakeProvider(reply=lambda s, m: f"answer {len(m)}")
    agent = AgentZero(BRAND, fake)
    agent.ask("first")
    agent.ask("second")
    assert [m["role"] for m in fake.calls[-1][1]] == ["user", "assistant", "user"]


def test_grading():
    assert grade("We make candles.", {"expect": [["candles"]]})[0]
    assert not grade("We make soap.", {"expect": [["candles"]]})[0]
    assert grade(f"{UNKNOWN_MARKER} Price is not listed.", {"expect_unknown": True})[0]
    assert not grade("It costs £20.", {"expect_unknown": True})[0]


def test_qa_runner_with_fake_model():
    def reply(system, messages):
        q = messages[-1]["content"]
        return "Slow-poured candles." if "make" in q else f"{UNKNOWN_MARKER}"

    results = run_qa(
        AgentZero(BRAND, FakeProvider(reply=reply)),
        BRAND.path / "evals" / "agent-zero-questions.yaml",
    )
    assert [r.passed for r in results] == [True, True]


def test_cost_only_for_paid_models():
    assert cost_usd(Usage("fake", "x", 1000, 1000)) == 0
    assert cost_usd(Usage("anthropic", "claude-haiku-5-5", 1_000_000, 0)) == 0.10
