"""The monthly limit (engine/budget.py): one BudgetGuard around every provider, read from
data/settings.json, with spend from the usage log. FakeProvider only: no network, no cost."""

import sys
from datetime import UTC, datetime

import pytest

from engine.budget import BudgetExceeded, BudgetGuard, SpendReader, guarded
from engine.llm import FakeProvider, Usage
from engine.panel_settings import Budget, PanelStore
from engine.usage import log_usage

ASK = {"brand": "example-brand", "message": "Hello?", "route": "agent_zero"}


def spend(settings, usd: float) -> None:
    """Log calls costing `usd` this month (Sonnet input is US$2 per million tokens)."""
    tokens = int(usd / 2 * 1_000_000)
    log_usage(
        Usage("anthropic", "claude-sonnet-5-5", input_tokens=tokens), "content", settings.usage_log
    )


def set_limit(settings, limit: float, warn: int = 80, hard_stop: bool = True) -> None:
    budget = Budget(monthly_limit_usd=limit, warn_at_percent=warn, hard_stop=hard_stop)
    PanelStore.for_settings(settings).update(lambda s: setattr(s, "budget", budget))


def fake() -> FakeProvider:
    return FakeProvider(reply=lambda _s, _m: "fake answer")


def test_under_the_limit_calls_go_through(make_settings):
    settings = make_settings()
    set_limit(settings, 10)
    spend(settings, 2)
    guard = BudgetGuard(fake(), settings)
    assert guard.complete("system", [{"role": "user", "content": "hi"}]).text == "fake answer"
    assert guard.name == "fake" and guard.model == "fake-model"  # looks like the provider


@pytest.mark.parametrize(
    ("spent", "hard_stop", "allowed", "status"),
    [
        (2, True, True, "ok"),
        (8.5, True, True, "warning"),  # 85% >= warn_at_percent 80: a warning, still runs
        (10, True, False, "stopped"),  # at the limit counts as reached
        (12, True, False, "stopped"),
        (12, False, True, "warning"),  # hard stop off: over the limit is only a warning
    ],
)
def test_the_api_follows_the_limit(make_client, spent, hard_stop, allowed, status):
    client = make_client(provider="fake")
    set_limit(client.settings, 10, hard_stop=hard_stop)
    spend(client.settings, spent)
    summary = client.get("/api/usage/summary").json()
    assert summary["status"] == status
    assert summary["limit_usd"] == 10 and summary["percent_used"] == pytest.approx(spent * 10)
    r = client.post("/api/ask", json=ASK)
    if allowed:
        assert r.status_code == 200, r.text
    else:
        assert r.status_code == 429
        assert r.json()["detail"] == f"Monthly limit reached (${spent:.2f} of $10.00)"
        assert client.provider.calls == []  # stopped before the model was called


def test_the_cli_is_stopped_too(make_settings, monkeypatch, capsys):
    """The same guard covers `engine ask`: get_provider() returns a guarded provider."""
    from engine import cli

    settings = make_settings(provider="fake")
    set_limit(settings, 1)
    spend(settings, 3)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["engine", "ask", "What do we sell?"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert str(stopped.value) == "Error: Monthly limit reached ($3.00 of $1.00)"


def test_the_legacy_chat_page_gets_429(make_client):
    client = make_client(provider="fake")
    set_limit(client.settings, 1)
    spend(client.settings, 2)
    client.post("/api/login", json={"password": "test-password"})
    r = client.post("/api/chat", json={"message": "hi"})
    assert r.status_code == 429 and "Monthly limit reached" in r.json()["detail"]


def test_a_new_limit_applies_to_the_next_call(make_settings):
    settings = make_settings()
    spend(settings, 5)
    guard = guarded(fake(), settings)
    set_limit(settings, 4)
    with pytest.raises(BudgetExceeded):
        guard.complete("s", [])
    set_limit(settings, 50)
    guard.complete("s", [])  # raised again: no restart needed
    assert guarded(guard, settings) is guard  # never wrapped twice


def test_without_a_saved_limit_the_config_budget_applies(make_client):
    client = make_client(monthly_budget_usd=25)
    body = client.get("/api/settings/budget").json()
    assert body == {
        "monthly_limit_usd": 25.0,
        "warn_at_percent": 80,
        "hard_stop": True,
        "saved": False,
        "currency": "USD",
    }


def test_budget_put_is_validated_and_saved(make_client):
    client = make_client()
    for bad in (
        {"monthly_limit_usd": 0},
        {"monthly_limit_usd": -5},
        {"monthly_limit_usd": 10, "warn_at_percent": 0},
    ):
        assert client.put("/api/settings/budget", json=bad).status_code == 422
    r = client.put(
        "/api/settings/budget",
        json={"monthly_limit_usd": 12.5, "warn_at_percent": 70, "hard_stop": False},
    )
    assert r.status_code == 200 and r.json()["saved"] is True
    assert client.get("/api/settings/budget").json()["monthly_limit_usd"] == 12.5


def test_demo_mode_cannot_change_the_limit(make_client):
    client = make_client(provider="fake", demo_only=True)
    r = client.put("/api/settings/budget", json={"monthly_limit_usd": 999})
    assert (
        r.status_code == 403 and r.json()["detail"] == "Settings can't be changed on the demo link"
    )
    assert client.get("/api/settings/budget").json()["saved"] is False


def test_spend_counts_this_month_only_and_rereads_on_change(make_settings):
    settings = make_settings()
    settings.usage_log.parent.mkdir(parents=True)
    settings.usage_log.write_text(
        '{"time": "2020-01-05T10:00:00+00:00", "agent": "content", "provider": "anthropic", '
        '"model": "claude-sonnet-5-5", "input_tokens": 9000000, "output_tokens": 0}\n'
    )
    reader = SpendReader(settings.usage_log)
    assert reader.month_spend(datetime.now(UTC)) == 0.0  # last month's spend doesn't count
    spend(settings, 1)
    assert reader.month_spend(datetime.now(UTC)) == pytest.approx(1.0)


def test_the_demo_link_never_shows_the_owners_real_spending(make_client):
    from tests.conftest import PRIVATE

    client = make_client(provider="fake", demo_only=True)
    log_usage(
        Usage("anthropic", "claude-sonnet-5-5", input_tokens=5_000_000),
        "content",
        client.settings.usage_log,
        brand=PRIVATE,
    )
    log_usage(
        Usage("anthropic", "claude-sonnet-5-5", input_tokens=1000),
        "content",
        client.settings.usage_log,
    )
    summary = client.get("/api/usage/summary").json()
    assert summary["month_spend_usd"] is None and summary["percent_used"] is None
