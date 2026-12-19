"""Part B2: the limits that protect a public demo's free key. A fake clock moves time, so
no test waits; FakeProvider answers, so nothing is called or paid for."""

from datetime import UTC, datetime

import pytest

from engine.api.demo import (
    KEYS_LOCKED,
    SETTINGS_LOCKED,
    TOO_MANY_MINUTE,
    TOO_MANY_VISITOR_DAY,
    WRITES_OFF,
    RateLimiter,
)
from engine.budget import BudgetGuard, DailyCap, DailyCapReached
from engine.llm import FakeProvider

ASK = {"brand": "example-brand", "message": "Hello?", "route": "agent_zero"}
EXAMPLE = {"brand": "example-brand"}


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 19, 9, 0, tzinfo=UTC).timestamp()

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


def demo(make_client, clock, **overrides):
    return make_client(provider="fake", demo_only=True, clock=clock, **overrides)


def ask(client, ip="1.1.1.1", **body):
    return client.post("/api/ask", json={**ASK, **body}, headers={"X-Forwarded-For": ip})


def test_five_a_minute_per_visitor(make_client, clock):
    client = demo(make_client, clock)
    for _ in range(5):
        assert ask(client).status_code == 200
    r = ask(client)
    assert r.status_code == 429 and r.json()["detail"] == TOO_MANY_MINUTE
    assert ask(client, ip="2.2.2.2").status_code == 200  # another visitor is not affected
    clock.now += 61
    assert ask(client).status_code == 200  # a minute later: allowed again


def test_thirty_a_day_per_visitor(make_client, clock):
    client = demo(make_client, clock, demo_max_requests_per_visitor_hour=1000)
    for i in range(30):
        clock.now += 13  # under 5 a minute
        assert ask(client).status_code == 200, i
    clock.now += 61
    r = ask(client)
    assert r.status_code == 429 and r.json()["detail"] == TOO_MANY_VISITOR_DAY
    clock.now += 86_400  # tomorrow (UTC)
    assert ask(client).status_code == 200


def test_the_first_forwarded_hop_is_the_visitor_which_a_client_can_fake(make_client, clock):
    """The spoofing caveat, written down as a test: a made-up first hop is a new visitor.
    That's why the limits below don't depend on the IP."""
    client = demo(make_client, clock)
    for n in range(8):
        r = client.post("/api/ask", json=ASK, headers={"X-Forwarded-For": f"10.0.0.{n}, 9.9.9.9"})
        assert r.status_code == 200


def test_daily_call_cap_covers_every_visitor(make_client, clock):
    client = demo(make_client, clock, daily_call_cap=2)
    assert ask(client, ip="1.1.1.1").status_code == 200
    assert ask(client, ip="2.2.2.2").status_code == 200
    r = ask(client, ip="3.3.3.3")
    assert r.status_code == 429
    assert r.json()["detail"] == "The demo has had a busy day. Try again tomorrow."
    clock.now += 86_400
    assert ask(client, ip="3.3.3.3").status_code == 200


def test_daily_cap_counts_calls_not_requests():
    clock = Clock()
    cap = DailyCap(3, clock=clock)
    for _ in range(3):
        cap.take()
    with pytest.raises(DailyCapReached):
        cap.take()


def test_message_length_is_limited(make_client, clock):
    client = demo(make_client, clock)
    assert ask(client, message="x" * 2000).status_code == 200
    r = ask(client, message="x" * 2001)
    assert r.status_code == 422 and "2,000 characters" in r.json()["detail"]
    r = client.post("/api/knowledge/draft", json={**EXAMPLE, "text": "y" * 5000})
    assert r.status_code == 422


def test_demo_calls_ask_for_fewer_tokens(make_settings):
    asked: list[int] = []

    class Recording(FakeProvider):
        def complete(self, system, messages, max_tokens=4000):
            asked.append(max_tokens)
            return super().complete(system, messages, max_tokens)

    provider = Recording(reply=lambda _s, _m: "ok")
    BudgetGuard(provider, make_settings(demo_only=True, provider="fake")).complete("s", [])
    BudgetGuard(provider, make_settings()).complete("s", [])
    assert asked == [2000, 4000]  # DEMO_MAX_TOKENS on the demo link only


@pytest.mark.parametrize(
    ("method", "path", "body", "detail"),
    [
        ("POST", "/api/settings/keys", {"provider": "gemini", "key": "AIza-x"}, KEYS_LOCKED),
        ("DELETE", "/api/settings/keys/gemini", None, KEYS_LOCKED),
        ("PUT", "/api/settings/budget", {"monthly_limit_usd": 9}, SETTINGS_LOCKED),
        (
            "PUT",
            "/api/settings/models",
            {"agent": "content", "provider": "fake", "model": "fake-model"},
            SETTINGS_LOCKED,
        ),
        (
            "PUT",
            "/api/knowledge/positioning.yaml?brand=example-brand",
            {"entries": []},
            "Demo mode: editing brand knowledge is turned off",
        ),
        ("PATCH", "/api/reports/r1?brand=example-brand", {"status": "reviewed"}, WRITES_OFF),
    ],
)
def test_every_write_is_refused(make_client, clock, method, path, body, detail):
    client = demo(make_client, clock)
    r = client.request(method, path, json=body)
    assert r.status_code == 403 and r.json()["detail"] == detail


def test_reading_still_works(make_client, clock):
    client = demo(make_client, clock)
    for path in (
        "/api/settings/keys",
        "/api/settings/budget",
        "/api/settings/models",
        "/api/usage/history",
    ):
        assert client.get(path).status_code == 200, path


def test_cors_allows_only_the_allowed_origin(make_client, clock):
    client = demo(make_client, clock, allowed_origin="https://portfolio.example")
    preflight = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    ok = client.options("/api/ask", headers={"Origin": "https://portfolio.example", **preflight})
    assert ok.headers.get("access-control-allow-origin") == "https://portfolio.example"
    other = client.options("/api/ask", headers={"Origin": "https://elsewhere.example", **preflight})
    assert "access-control-allow-origin" not in other.headers
    # A refusal still carries the header, so the allowed page can show the reason.
    r = client.put("/api/settings/budget", json={}, headers={"Origin": "https://portfolio.example"})
    assert (
        r.status_code == 403
        and r.headers["access-control-allow-origin"] == "https://portfolio.example"
    )


def test_no_allowed_origin_means_no_cors(make_client, clock):
    client = demo(make_client, clock)
    r = client.get("/api/brands", headers={"Origin": "https://elsewhere.example"})
    assert "access-control-allow-origin" not in r.headers


def test_limiter_minute_window_unit():
    clock = Clock()
    limiter = RateLimiter(per_visitor_hour=100, per_day=100, clock=clock, per_visitor_minute=2)
    assert limiter.take("a") is None and limiter.take("a") is None
    assert limiter.take("a") == TOO_MANY_MINUTE
    clock.now += 60.5
    assert limiter.take("a") is None
