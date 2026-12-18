"""Live checks against a real local Ollama model. Opt-in: `uv run pytest -m ollama`.

Skipped by default (pyproject.toml: addopts = -m 'not ollama'), and skipped anyway when no
server is running. Uses OLLAMA_URL and OLLAMA_MODEL from .env, like the engine.
"""

import pytest
from pydantic import BaseModel

from engine.agents.agent_zero_loop import TOOLS
from engine.config import Settings
from engine.llm import OllamaProvider

pytestmark = pytest.mark.ollama


@pytest.fixture(scope="module")
def ollama() -> OllamaProvider:
    import httpx2

    settings = Settings(brand="example-brand")
    try:
        tags = httpx2.get(f"{settings.ollama_url}/api/tags", timeout=3).json()
    except Exception:
        pytest.skip(f"no Ollama server at {settings.ollama_url}")
    names = {m["name"] for m in tags.get("models", [])}
    if settings.ollama_model not in names and f"{settings.ollama_model}:latest" not in names:
        pytest.skip(f"model {settings.ollama_model} not pulled (have: {sorted(names)})")
    return OllamaProvider(settings)


class Verdict(BaseModel):
    is_calm: bool
    reason: str


def test_plain_answer(ollama):
    c = ollama.complete(
        "Answer in one word.", [{"role": "user", "content": "Capital of France?"}], 50
    )
    assert "paris" in c.text.lower() and c.usage.output_tokens > 0


def test_structured_output_matches_the_schema(ollama):
    c = ollama.complete_json(
        "You judge tone.",
        [{"role": "user", "content": "Is this calm? 'A quiet candle.'"}],
        Verdict,
        200,
    )
    assert isinstance(c.parsed, Verdict)


def test_tool_call(ollama):
    step = ollama.step(
        "You manage specialists. Use the seo_agent tool for search questions.",
        [{"role": "user", "content": "Find search keywords for slow candle making."}],
        TOOLS,
        max_tokens=300,
    )
    assert step.tool_calls and step.tool_calls[0].name == "seo_agent"
