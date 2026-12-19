"""Part 5a: DEMO_ONLY mode for the public demo link."""

import logging

import pytest

from engine.api.demo import BLOCKED, READ_ONLY, DemoSettingsError
from engine.brand import load_brand
from engine.llm import FakeProvider
from engine.web.app import app_from_env, create_app
from tests.conftest import PRIVATE

EXAMPLE = {"brand": "example-brand"}
HIDDEN = {"brand": PRIVATE}


@pytest.fixture
def demo(make_client):
    return make_client(provider="fake", demo_only=True)


def test_health(make_client, demo):
    assert make_client().get("/health").json() == {"ok": True, "demo": False}
    assert demo.get("/health").json() == {"ok": True, "demo": True}


def test_brands_list_is_filtered(demo):
    assert demo.get("/api/brands").json() == [
        {"id": "example-brand", "name": "Example Brand", "is_demo": True}
    ]


def test_example_brand_is_allowed(demo):
    for path in (
        "/api/agents",
        "/api/usage/summary",
        "/api/activity",
        "/api/knowledge",
        "/api/knowledge/positioning.yaml",
        "/api/reports",
        "/api/clients",
        "/api/clients/C001",
    ):
        assert demo.get(path, params=EXAMPLE).status_code == 200, path
    r = demo.post("/api/ask", json={**EXAMPLE, "message": "Hello?", "route": "agent_zero"})
    assert r.status_code == 200 and r.json()["reply"] == "fake answer"  # body reached the app


@pytest.mark.parametrize(
    "path",
    [
        "/api/agents",
        "/api/usage/summary",
        "/api/activity",
        "/api/knowledge",
        "/api/knowledge/positioning.yaml",
        "/api/reports",
        "/api/clients",
        "/api/clients/C001",
    ],
)
def test_private_brand_in_the_query_is_blocked(demo, path):
    r = demo.get(path, params=HIDDEN)
    assert r.status_code == 403 and r.json()["detail"] == BLOCKED


def test_private_brand_in_the_body_is_blocked_before_any_model_call(make_client):
    fake = FakeProvider(reply=lambda _s, _m: "should not be called")
    demo = make_client(fake, provider="fake", demo_only=True)
    for path, body in (
        ("/api/ask", {**HIDDEN, "message": "hi", "route": "auto"}),
        ("/api/knowledge/draft", {**HIDDEN, "text": "notes"}),
    ):
        r = demo.post(path, json=body)
        assert r.status_code == 403 and r.json()["detail"] == BLOCKED
    assert fake.calls == []


def test_private_brand_in_the_path_is_blocked(demo):
    assert demo.get(f"/api/reports/{PRIVATE}", params=EXAMPLE).status_code == 403
    assert demo.get(f"/panel/{PRIVATE}").status_code == 403


def test_a_second_brand_value_cannot_sneak_past(demo):
    r = demo.get(f"/api/agents?brand=example-brand&brand={PRIVATE}")
    assert r.status_code == 403


def test_brand_files_are_never_read_for_a_blocked_request(demo, monkeypatch):
    import engine.api.routes as routes

    def boom(*_args, **_kwargs):
        raise AssertionError("a brand file was read")

    monkeypatch.setattr(routes, "load_brand", boom)
    monkeypatch.setattr(routes.Brands, "path", boom)
    assert demo.get("/api/agents", params=HIDDEN).status_code == 403
    assert demo.post("/api/ask", json={**HIDDEN, "message": "x"}).status_code == 403


def test_knowledge_is_read_only(demo):
    data = demo.get("/api/knowledge/positioning.yaml", params=EXAMPLE).json()
    r = demo.put("/api/knowledge/positioning.yaml", params=EXAMPLE, json=data)
    assert r.status_code == 403 and r.json()["detail"] == READ_ONLY


def test_the_original_page_follows_the_same_rule(make_settings):
    settings = make_settings(provider="fake", demo_only=True, brand=PRIVATE)
    app = create_app(
        load_brand(settings.brand_dir),
        FakeProvider(reply=lambda s, m: ""),
        "pw",
        settings.usage_log,
        settings=settings,
    )
    from fastapi.testclient import TestClient

    client = TestClient(app)
    for path in ("/", "/api/me"):
        assert client.get(path).status_code == 403
    assert client.post("/api/login", json={"password": "pw"}).status_code == 403
    assert client.get("/health").status_code == 200


def test_startup_is_refused_on_the_paid_provider(make_client):
    with pytest.raises(DemoSettingsError, match="PROVIDER=anthropic"):
        make_client(provider="anthropic", demo_only=True)


def test_the_factory_explains_the_refusal(monkeypatch, capsys, brands_dir):
    monkeypatch.setenv("DEMO_ONLY", "true")
    monkeypatch.setenv("PROVIDER", "anthropic")
    monkeypatch.setenv("BRANDS_DIR", str(brands_dir))
    with pytest.raises(SystemExit):
        app_from_env()
    err = capsys.readouterr().err
    assert "did not start" in err and "paid Claude credit" in err


def demo_env(monkeypatch, brands_dir, tmp_path) -> None:
    monkeypatch.setenv("DEMO_ONLY", "true")
    monkeypatch.setenv("PROVIDER", "fake")
    monkeypatch.setenv("BRAND", PRIVATE)
    monkeypatch.setenv("BRANDS_DIR", str(brands_dir))
    monkeypatch.setenv("USAGE_LOG", str(tmp_path / "usage.jsonl"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


def test_the_factory_never_loads_a_private_brand(monkeypatch, brands_dir, tmp_path):
    import shutil

    from fastapi.testclient import TestClient

    shutil.rmtree(brands_dir / PRIVATE)  # only demo brands on disk, as in the image
    demo_env(monkeypatch, brands_dir, tmp_path)
    client = TestClient(app_from_env())
    assert client.get("/api/me").json()["brand"] == "Example Brand"


def test_a_demo_refuses_to_start_next_to_a_private_brand(monkeypatch, brands_dir, tmp_path, capsys):
    """Part B1: with DEMO_ONLY, a private brand folder on disk stops the start. The message
    gives a count, not the folder's name (hosting services keep their logs)."""
    demo_env(monkeypatch, brands_dir, tmp_path)
    with pytest.raises(SystemExit) as stopped:
        app_from_env()
    assert stopped.value.code == 1
    err = capsys.readouterr().err
    assert "1 other brand folder" in err and PRIVATE not in err


def test_startup_is_logged(make_client, caplog):
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        make_client(provider="fake", demo_only=True)
    assert "DEMO_ONLY on: serving example-brand only" in caplog.text


def test_demo_only_off_changes_nothing(make_client):
    client = make_client(provider="gemini")  # the default: DEMO_ONLY=false
    assert len(client.get("/api/brands").json()) == 2
    assert client.get("/api/agents", params=HIDDEN).status_code == 200
    data = client.get("/api/knowledge/positioning.yaml", params=HIDDEN).json()
    assert (
        client.put("/api/knowledge/positioning.yaml", params=HIDDEN, json=data).status_code == 200
    )
    # the free-tier rule from Part 2 still applies on its own
    r = client.post("/api/ask", json={**HIDDEN, "message": "hi"})
    assert r.status_code == 403 and "paid Claude provider" in r.json()["detail"]
    make_client(provider="anthropic")  # starts fine with the paid provider


# --- Paid demo: access code and caps -------------------------------------------------

ASK = {**EXAMPLE, "message": "Hello?", "route": "agent_zero"}


@pytest.fixture
def paid_demo(make_client):
    return make_client(provider="anthropic", demo_only=True, demo_access_code="open-sesame")


def test_paid_demo_starts_with_an_access_code(paid_demo, make_client):
    assert paid_demo.get("/health").status_code == 200
    with pytest.raises(DemoSettingsError, match="DEMO_ACCESS_CODE"):
        make_client(provider="anthropic", demo_only=True, demo_access_code="")


def test_model_calls_need_the_code(paid_demo):
    from engine.api.demo import CODE_NEEDED

    for headers in ({}, {"X-Access-Code": "wrong"}):
        r = paid_demo.post("/api/ask", json=ASK, headers=headers)
        assert r.status_code == 401 and r.json()["detail"] == CODE_NEEDED
    r = paid_demo.post("/api/knowledge/draft", json={**EXAMPLE, "text": "x"})
    assert r.status_code == 401
    r = paid_demo.post("/api/ask", json=ASK, headers={"X-Access-Code": "open-sesame"})
    assert r.status_code == 200 and r.json()["reply"] == "fake answer"


def test_reading_needs_no_code(paid_demo):
    assert paid_demo.get("/api/brands").status_code == 200
    assert paid_demo.get("/api/knowledge", params=EXAMPLE).status_code == 200


def test_visitor_hourly_cap(make_client):
    from engine.api.demo import TOO_MANY_VISITOR

    client = make_client(provider="fake", demo_only=True, demo_max_requests_per_visitor_hour=2)
    a = {"X-Forwarded-For": "1.1.1.1"}
    assert client.post("/api/ask", json=ASK, headers=a).status_code == 200
    assert client.post("/api/ask", json=ASK, headers=a).status_code == 200
    r = client.post("/api/ask", json=ASK, headers=a)
    assert r.status_code == 429 and r.json()["detail"] == TOO_MANY_VISITOR
    b = {"X-Forwarded-For": "2.2.2.2"}
    assert client.post("/api/ask", json=ASK, headers=b).status_code == 200


def test_daily_cap_covers_everyone(make_client):
    from engine.api.demo import TOO_MANY_DAY

    client = make_client(provider="fake", demo_only=True, demo_max_requests_per_day=2)
    for ip in ("1.1.1.1", "2.2.2.2"):
        h = {"X-Forwarded-For": ip}
        assert client.post("/api/ask", json=ASK, headers=h).status_code == 200
    r = client.post("/api/ask", json=ASK, headers={"X-Forwarded-For": "3.3.3.3"})
    assert r.status_code == 429 and r.json()["detail"] == TOO_MANY_DAY


def test_limiter_window_and_day_reset():
    from engine.api.demo import RateLimiter

    now = [86_400 * 100.0]
    limiter = RateLimiter(per_visitor_hour=1, per_day=2, clock=lambda: now[0])
    assert limiter.take("a") is None
    assert limiter.take("a") is not None  # same hour
    now[0] += 3601
    assert limiter.take("a") is None  # new hour
    assert limiter.take("b") is not None  # day cap of 2 reached
    now[0] += 86_400
    assert limiter.take("b") is None  # new day
