"""Part 4: the control panel is served at /panel, stays brand-free, and runs offline."""

import pytest

from engine.config import REPO_ROOT
from engine.contracts import RoutePlan
from engine.llm import OFFLINE_TEXT, OfflineProvider, get_provider

PANEL = REPO_ROOT / "engine" / "web" / "panel"


def test_panel_is_served(make_client):
    client = make_client()
    r = client.get("/panel", follow_redirects=False)
    assert r.status_code in (307, 308) and r.headers["location"] == "/panel/"
    page = client.get("/panel/")
    assert page.status_code == 200 and "Content-Security-Policy" in page.text
    assert client.get("/panel/panel.js").status_code == 200
    assert client.get("/panel/panel.css").status_code == 200


def test_the_panel_names_no_brand():
    """The name comes from GET /api/brands, never from the files."""
    import yaml
    from test_engine_is_brand_agnostic import brand_words

    names = set()
    for config in (REPO_ROOT / "brands").glob("*/brand.yaml"):
        names.add(yaml.safe_load(config.read_text())["display_name"].lower())
    for path in PANEL.iterdir():
        text = path.read_text().lower()
        found = [w for w in brand_words() | names if w in text]
        assert found == [], f"{path.name} names a brand: {found}"


def test_the_panel_never_writes_html_from_data():
    js = (PANEL / "panel.js").read_text()
    code = "\n".join(line for line in js.splitlines() if not line.lstrip().startswith("//"))
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert unsafe not in code


def test_offline_provider_fills_any_schema():
    provider = get_provider(_settings(provider="fake"))
    assert isinstance(provider.inner, OfflineProvider)  # inside the BudgetGuard
    plan = provider.complete_json("system", [{"role": "user", "content": "hi"}], RoutePlan)
    assert plan.parsed.kind == "answer"  # the first Literal choice: Agent Zero answers
    assert len(plan.parsed.steps) == 1  # a list of models gets one placeholder item
    assert provider.complete("s", []).text == OFFLINE_TEXT


@pytest.mark.parametrize(
    "route", ["auto", "agent_zero", "content", "research", "seo", "competitor", "crm"]
)
def test_every_route_runs_offline(make_client, route):
    client = make_client(OfflineProvider(), provider="fake")
    r = client.post("/api/ask", json={"brand": "example-brand", "message": "Hi", "route": route})
    assert r.status_code == 200, r.text
    assert r.json()["total_cost_usd"] == 0.0


def test_offline_suggest_and_draft(make_client):
    client = make_client(OfflineProvider(), provider="fake")
    assert (
        client.post("/api/clients/C001/suggest", params={"brand": "example-brand"}).status_code
        == 200
    )
    draft = client.post("/api/knowledge/draft", json={"brand": "example-brand", "text": "notes"})
    assert draft.status_code == 200 and draft.json()["saved"] is False


def _settings(**values):
    from engine.config import Settings

    return Settings(_env_file=None, brand="example-brand", **values)
