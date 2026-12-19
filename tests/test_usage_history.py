"""Usage history from our own log, and the optional Anthropic cost-report cross-check.
HTTP is mocked and the clock is fake: no real request, no waiting."""

import json
from datetime import UTC, datetime

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.api.billing import build_billing_router
from engine.secrets import SERVICE, KeyStore
from tests.conftest import PRIVATE

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
ADMIN = "sk-ant-admin01-" + "z" * 80 + "ADMN"


def row(day: str, agent="content", model="claude-sonnet-5-5", tokens=500_000, **extra) -> dict:
    """One logged call. 500,000 Sonnet input tokens cost US$1.00."""
    return {
        "time": f"{day}T10:00:00+00:00",
        "agent": agent,
        "provider": "anthropic" if model.startswith("claude") else "gemini",
        "model": model,
        "input_tokens": tokens,
        "output_tokens": 0,
        **extra,
    }


def write(settings, rows) -> None:
    settings.usage_log.parent.mkdir(parents=True, exist_ok=True)
    settings.usage_log.write_text("".join(json.dumps(r) + "\n" for r in rows))


class Clock:
    def __init__(self):
        self.now = NOW.timestamp()

    def __call__(self) -> float:
        return self.now


def billing_client(settings, http=None, clock=None) -> TestClient:
    app = FastAPI()
    app.include_router(
        build_billing_router(settings, KeyStore(settings), http=http, clock=clock or Clock())
    )
    return TestClient(app)


ROWS = [
    row("2026-12-18", request="a"),
    row("2026-12-18", agent="brand_check", request="a"),  # same request: counted once
    row("2026-12-17", agent="content_eval"),  # CLI rows have no request id: one each
    row("2026-12-10", model="gemini-flash-lite-latest"),  # free
    row("2026-10-01"),  # outside 30 days
]


def test_history_by_day_lists_every_day(make_settings):
    settings = make_settings()
    write(settings, ROWS)
    body = billing_client(settings).get("/api/usage/history?days=30&group_by=day").json()
    assert len(body["rows"]) == 30 and body["rows"][0]["key"] == "2026-11-20"
    by_day = {r["key"]: r for r in body["rows"]}
    assert by_day["2026-12-18"] == {
        "key": "2026-12-18",
        "requests": 1,
        "input_tokens": 1_000_000,
        "output_tokens": 0,
        "cost_usd": 2.0,
    }
    assert by_day["2026-12-05"]["requests"] == 0  # a quiet day is shown, not skipped
    assert body["total"]["requests"] == 3 and body["total"]["cost_usd"] == 3.0


def test_history_by_agent_and_by_model(make_settings):
    settings = make_settings()
    write(settings, ROWS)
    client = billing_client(settings)
    agents = client.get("/api/usage/history?group_by=agent").json()["rows"]
    assert [(r["key"], r["cost_usd"]) for r in agents] == [("content", 2.0), ("agent_zero", 1.0)]
    models = client.get("/api/usage/history?group_by=model").json()["rows"]
    assert [r["key"] for r in models] == [
        "anthropic:claude-sonnet-5-5",
        "gemini:gemini-flash-lite-latest",
    ]
    assert client.get("/api/usage/history?group_by=week").status_code == 422
    assert client.get("/api/usage/history?days=0").status_code == 422


def test_history_csv_download(make_settings):
    settings = make_settings()
    write(settings, ROWS)
    r = billing_client(settings).get("/api/usage/history.csv?days=7&group_by=agent")
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="usage-by-agent-7d.csv"' in r.headers["content-disposition"]
    lines = r.text.strip().splitlines()
    assert lines[0] == "agent,requests,input_tokens,output_tokens,cost_usd"
    assert lines[1] == "content,2,1000000,0,2.000000" and lines[-1].startswith("total,")


def test_the_demo_link_shows_only_demo_brand_history(make_settings):
    settings = make_settings(demo_only=True, provider="fake")
    write(settings, [row("2026-12-18", brand=PRIVATE), row("2026-12-18", brand="example-brand")])
    total = billing_client(settings).get("/api/usage/history").json()["total"]
    assert total["cost_usd"] == 1.0


def test_no_admin_key_means_no_provider_check(make_settings):
    body = billing_client(make_settings()).get("/api/usage/provider").json()
    assert body["available"] is False and "admin key" in body["reason"]


def test_never_on_the_demo_link(make_settings, memory_keyring):
    memory_keyring.set_password(SERVICE, "anthropic_admin", ADMIN)
    settings = make_settings(demo_only=True, provider="fake")
    body = billing_client(settings).get("/api/usage/provider").json()
    assert body == {**body, "available": False, "reason": "Not available on the demo link."}


def cost_report(seen: list, status: int = 200) -> httpx2.Client:
    """Two pages, the way the real report paginates (has_more + next_page)."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        assert request.headers["x-api-key"] == ADMIN
        if status != 200:
            return httpx2.Response(status, json={"error": {"type": "api_error"}})
        if "page" not in request.url.params:
            return httpx2.Response(
                200,
                json={
                    "data": [
                        {
                            "starting_at": "2026-12-17T00:00:00Z",
                            "results": [{"amount": "150.0", "currency": "USD"}],
                        }
                    ],
                    "has_more": True,
                    "next_page": "page_2",
                },
            )
        return httpx2.Response(
            200,
            json={
                "data": [
                    {
                        "starting_at": "2026-12-18T00:00:00Z",
                        "results": [{"amount": "180.5"}, {"amount": "19.5"}],  # cents
                    }
                ],
                "has_more": False,
                "next_page": None,
            },
        )

    return httpx2.Client(transport=httpx2.MockTransport(handle))


def test_provider_check_compares_day_by_day_and_caches(make_settings, memory_keyring):
    memory_keyring.set_password(SERVICE, "anthropic_admin", ADMIN)
    settings = make_settings()
    write(settings, ROWS)
    seen: list = []
    clock = Clock()
    client = billing_client(settings, http=cost_report(seen), clock=clock)
    body = client.get("/api/usage/provider?month=2026-12").json()
    assert body["available"] is True and body["month"] == "2026-12"
    assert len(body["days"]) == 18  # 1-18 December: today (19th, UTC) isn't in the report
    days = {d["date"]: d for d in body["days"]}
    assert days["2026-12-17"] == {
        "date": "2026-12-17",
        "provider_cost_usd": 1.5,
        "our_log_usd": 1.0,
    }
    assert (
        days["2026-12-18"]["provider_cost_usd"] == 2.0 and days["2026-12-18"]["our_log_usd"] == 2.0
    )
    assert body["provider_total_usd"] == 3.5 and body["our_total_usd"] == 3.0
    assert body["difference_percent"] == pytest.approx(14.3)
    first = seen[0].url.params
    assert (first["starting_at"], first["ending_at"]) == (
        "2026-12-01T00:00:00Z",
        "2026-12-19T00:00:00Z",
    )
    assert seen[1].url.params["page"] == "page_2"

    client.get("/api/usage/provider?month=2026-12")
    assert len(seen) == 2  # within 10 minutes: served from the cache
    clock.now += 601
    client.get("/api/usage/provider?month=2026-12")
    assert len(seen) == 4  # stale: fetched again


def test_provider_errors_are_shown_and_not_cached(make_settings, memory_keyring):
    memory_keyring.set_password(SERVICE, "anthropic_admin", ADMIN)
    seen: list = []
    client = billing_client(make_settings(), http=cost_report(seen, status=500))
    for _ in range(2):
        body = client.get("/api/usage/provider").json()
        assert body["available"] is False and "500" in body["reason"]
    assert len(seen) == 2
    assert client.get("/api/usage/provider?month=2027-03").status_code == 422
    assert client.get("/api/usage/provider?month=december").status_code == 422
