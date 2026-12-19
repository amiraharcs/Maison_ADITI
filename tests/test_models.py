"""Models per agent (engine/models.py, /api/settings/models). Providers are fakes: the
factory below builds an offline provider that only remembers which model it was given."""

import pytest

from engine.agents.specialists import get_agents
from engine.brand import load_brand
from engine.budget import BudgetGuard
from engine.llm import OfflineProvider
from engine.models import AGENTS, ModelPicker, options
from engine.panel_settings import ModelChoice, PanelStore
from tests.conftest import PRIVATE

SONNET = {"provider": "anthropic", "model": "claude-sonnet-5-5"}


class Made(OfflineProvider):
    """What the factory returns: offline answers, named after the settings it was built from."""

    def __init__(self, settings):
        super().__init__()
        self.name = settings.provider
        self.model = {"anthropic": settings.model, "gemini": settings.gemini_model}.get(
            settings.provider, "?"
        )


def save(settings, agent, provider, model):
    PanelStore.for_settings(settings).update(
        lambda s: s.models.__setitem__(agent, ModelChoice(provider=provider, model=model))
    )


def test_options_come_from_the_price_table_plus_free_models(make_settings):
    found = options(make_settings(gemini_model="gemini-flash-lite-latest"))
    sonnet = next(o for o in found if o.model == "claude-sonnet-5-5")
    assert (sonnet.input_per_mtok_usd, sonnet.output_per_mtok_usd, sonnet.free) == (
        2.0,
        10.0,
        False,
    )
    gemini = next(o for o in found if o.provider == "gemini")
    assert gemini.model == "gemini-flash-lite-latest" and gemini.free
    assert {o.provider for o in found} == {"anthropic", "gemini", "ollama"}
    demo = options(make_settings(demo_only=True, provider="gemini"))
    assert demo and all(o.free for o in demo)  # the demo link: free providers only


def test_get_lists_every_agent_with_its_default(make_client):
    rows = make_client().get("/api/settings/models").json()
    assert [r["agent"] for r in rows] == list(AGENTS)
    assert all(r["provider"] == "anthropic" and r["model"] == "claude-haiku-5-5" for r in rows)
    assert all(not r["saved"] and r["prices"] == "estimated" and r["options"] for r in rows)


def test_put_accepts_only_listed_options(make_client):
    client = make_client()
    for bad in (
        {"agent": "content", "provider": "anthropic", "model": "claude-imaginary-9"},
        {"agent": "content", "provider": "openai", "model": "gpt-x"},
        {"agent": "nobody", **SONNET},
    ):
        assert client.put("/api/settings/models", json=bad).status_code == 422
    r = client.put("/api/settings/models", json={"agent": "content", **SONNET})
    assert r.status_code == 200 and r.json()["model"] == "claude-sonnet-5-5" and r.json()["saved"]
    back = {"agent": "content", "provider": "anthropic", "model": "claude-haiku-5-5"}
    r = client.put("/api/settings/models", json=back)  # the default again: entry removed
    assert r.json()["saved"] is False
    assert PanelStore.for_settings(client.settings).load().models == {}


def test_a_built_agent_uses_its_saved_model(make_settings):
    settings = make_settings()
    save(settings, "content", **SONNET)
    base = BudgetGuard(Made(settings), settings)
    pick = ModelPicker(settings, base, make=Made)
    agents = get_agents(load_brand(settings.brand_dir), base, pick)
    assert agents["content"].provider.model == "claude-sonnet-5-5"
    assert isinstance(agents["content"].provider, BudgetGuard)  # still under the limit
    assert agents["research"].provider is base  # nothing saved: the configured default
    assert pick("content") is pick("content")  # one provider per model, not per call


def test_the_api_runs_an_agent_on_its_saved_model(make_client):
    client = make_client(llm=OfflineProvider(), make_provider=Made)  # schema-valid answers
    client.put("/api/settings/models", json={"agent": "content", **SONNET})
    r = client.post(
        "/api/ask", json={"brand": "example-brand", "message": "A caption", "route": "content"}
    )
    assert r.status_code == 200, r.text
    content = [c["model"] for c in r.json()["calls"] if c["agent"] == "content"]
    # Drafts (and the rewrite after a failed check) on Sonnet; the content agent's own
    # brand checks on the brand check's model, which is still the default.
    assert content[0] == "claude-sonnet-5-5"
    assert set(content) == {"claude-sonnet-5-5", "fake-model"}
    agents = {a["name"]: a["model"] for a in client.get("/api/agents?brand=example-brand").json()}
    assert agents["content"] == "claude-sonnet-5-5" and agents["seo"] == "claude-haiku-5-5"


@pytest.mark.parametrize(
    ("overrides", "why"),
    [
        ({"provider": "fake"}, "offline never reaches the network"),
        ({"provider": "gemini", "demo_only": True}, "the demo link never spends credit"),
    ],
)
def test_saved_paid_choices_are_ignored_where_they_must_be(make_settings, overrides, why):
    settings = make_settings(**overrides)
    save(settings, "content", **SONNET)
    base = BudgetGuard(Made(settings), settings)
    assert ModelPicker(settings, base, make=Made)("content") is base, why


def test_demo_mode_cannot_change_models(make_client):
    client = make_client(provider="fake", demo_only=True)
    r = client.put(
        "/api/settings/models", json={"agent": "content", "provider": "fake", "model": "fake-model"}
    )
    assert (
        r.status_code == 403 and r.json()["detail"] == "Settings can't be changed on the demo link"
    )


def test_one_free_tier_agent_keeps_private_brand_data_home(make_client):
    """Private brands run only on the paid provider: an agent saved as Gemini counts too."""
    client = make_client(make_provider=Made, gemini_model="gemini-flash-lite-latest")
    ask = {"brand": PRIVATE, "message": "hi", "route": "agent_zero"}
    assert client.post("/api/ask", json=ask).status_code == 200
    save(client.settings, "seo", "gemini", "gemini-flash-lite-latest")
    r = client.post("/api/ask", json=ask)
    assert r.status_code == 403 and "paid Claude provider" in r.json()["detail"]


def test_offline_shows_the_saved_choice_but_does_not_use_it(make_client):
    """PROVIDER=fake: the card keeps what you picked (in_use: false), the agent runs offline."""
    client = make_client(provider="fake")
    r = client.put("/api/settings/models", json={"agent": "content", **SONNET})
    assert r.json() | {"options": None} == {
        "agent": "content",
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "saved": True,
        "in_use": False,
        "options": None,
        "prices": "estimated",
    }
    agents = {a["name"]: a["model"] for a in client.get("/api/agents?brand=example-brand").json()}
    assert agents["content"] == "fake-model"  # what really runs
    assert client.get("/api/settings/info").json()["offline"] is True
