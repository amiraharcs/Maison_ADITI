"""Part 1 of the control panel API: brands, agents, usage summary, activity."""

import json
from datetime import UTC, datetime, timedelta

from engine.api.stats import append_check

NOW = datetime.now(UTC)
LAST_YEAR = NOW - timedelta(days=400)


def row(agent, brand="example-brand", when=NOW, tokens=1_000_000, request="r1", **extra):
    # 1M input tokens on claude-haiku-5-5 cost exactly $0.10 (engine/usage.py PRICES).
    return {
        "time": when.isoformat(),
        "agent": agent,
        "provider": "anthropic",
        "model": "claude-haiku-5-5",
        "input_tokens": tokens,
        "output_tokens": 0,
        "cost_usd": 0.1,
        **({"brand": brand} if brand else {}),
        **({"request": request} if request else {}),
        **extra,
    }


def write_log(client, rows):
    log = client.settings.usage_log
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_brands_lists_folders_and_marks_only_the_example_as_demo(make_client):
    brands = make_client().get("/api/brands").json()
    assert brands == [
        {"id": "example-brand", "name": "Example Brand", "is_demo": True},
        {"id": "private-house", "name": "Private House", "is_demo": False},
    ]  # _template is skipped


def test_unknown_brand_is_a_clear_404(make_client):
    client = make_client()
    for path in ("/api/agents", "/api/usage/summary", "/api/activity"):
        r = client.get(path, params={"brand": "nobody"})
        assert r.status_code == 404
        assert "Unknown brand 'nobody'" in r.json()["detail"]
    # path tricks are rejected by the id pattern, before the file system is touched
    assert client.get("/api/agents", params={"brand": "../brands"}).status_code == 404


def test_agents_with_an_empty_log_have_no_numbers(make_client):
    agents = make_client(model="claude-sonnet-5-5").get(
        "/api/agents", params={"brand": "example-brand"}
    )
    names = [a["name"] for a in agents.json()]
    assert names == ["agent_zero", "content", "research", "competitor", "seo", "crm"]
    for a in agents.json():
        assert a["model"] == "claude-sonnet-5-5"  # from config
        assert a["last_run"] is None and a["cost_month_usd"] is None
        assert a["status"] == ("provisional" if a["name"] == "crm" else "ready")


def test_agents_last_run_and_month_cost_come_from_the_log(make_client):
    client = make_client()
    write_log(
        client,
        [
            row("content"),
            row("content_eval"),  # an eval run still costs money: counted
            row("content", when=LAST_YEAR),  # last year: last_run only, not this month
            row("agent_zero_web"),
            row("brand_check"),  # Agent Zero's skill
            row("content", brand="private-house"),  # another brand: not counted
            row("content", brand=None),  # old untagged row: not counted for any brand
        ],
    )
    agents = {a["name"]: a for a in client.get("/api/agents?brand=example-brand").json()}
    assert agents["content"]["cost_month_usd"] == 0.2
    assert agents["content"]["last_run"] == NOW.isoformat()
    assert agents["agent_zero"]["cost_month_usd"] == 0.2
    assert agents["seo"]["cost_month_usd"] is None


def test_usage_summary_is_null_without_data(make_client):
    summary = make_client().get("/api/usage/summary?brand=example-brand").json()
    assert summary == {
        "month_spend_usd": None,
        "budget_usd": 40.0,  # the MONTHLY_BUDGET_USD default
        "requests": None,
        "brand_check_pass_rate": None,
        "avg_cost_usd": None,
        # The monthly limit (Part A2): MONTHLY_BUDGET_USD until one is saved in the panel.
        "limit_usd": 40.0,
        "warn_at_percent": 80,
        "hard_stop": True,
        "percent_used": None,
        "status": "ok",
    }


def test_usage_summary_from_the_logs(make_client):
    client = make_client(monthly_budget_usd=25)
    write_log(
        client,
        [
            row("agent_zero", request="a"),
            row("content", request="a"),  # same request, two calls
            row("crm", request="b"),
            row("crm", request="old", when=LAST_YEAR),  # not this month
        ],
    )
    append_check(client.settings.usage_dir, "example-brand", "a", True, 100)
    append_check(client.settings.usage_dir, "example-brand", "b", False, 60)
    append_check(client.settings.usage_dir, "private-house", "x", False, 10)
    summary = client.get("/api/usage/summary?brand=example-brand").json()
    assert summary == {
        "month_spend_usd": 0.3,
        "budget_usd": 25.0,
        "requests": 2,
        "brand_check_pass_rate": 0.5,
        "avg_cost_usd": 0.15,
        "limit_usd": 25.0,
        "warn_at_percent": 80,
        "hard_stop": True,
        "percent_used": 1.2,  # account-wide: $0.30 of $25
        "status": "ok",
    }


def test_usage_summary_without_a_brand_is_the_whole_account(make_client):
    client = make_client()
    write_log(client, [row("content", request="a"), row("seo", brand="private-house", request="p")])
    whole = client.get("/api/usage/summary").json()
    assert whole["month_spend_usd"] == 0.2 and whole["requests"] == 2
    assert whole["brand_check_pass_rate"] is None


def test_activity_is_newest_first_and_limited(make_client):
    client = make_client()
    rows = [row("content", when=NOW - timedelta(minutes=i), tokens=i) for i in range(5)]
    write_log(client, [*rows, row("seo", brand="private-house")])
    items = client.get("/api/activity?brand=example-brand&limit=3").json()
    assert [i["time"] for i in items] == [r["time"] for r in rows[:3]]
    assert items[0] == {
        "agent": "content",
        "what": "claude-haiku-5-5 · 0 in / 0 out tokens · $0.0000",
        "time": rows[0]["time"],
    }
    assert client.get("/api/activity?brand=example-brand&limit=0").status_code == 422


def test_the_original_owner_page_still_works(make_client):
    client = make_client()
    assert client.get("/").status_code == 200
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401
    assert client.get("/api/me").json()["brand"] == "Example Brand"
