import json
from datetime import date

from engine.costs import budget_verdict, format_report, read_rows, since_days, summarise
from engine.llm import Usage
from engine.usage import cache_saving_usd, cost_usd, log_usage

HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"


def row(day, agent, model=HAIKU, provider="anthropic", **tokens):
    return {
        "time": f"{day}T10:00:00+00:00",
        "agent": agent,
        "provider": provider,
        "model": model,
        **tokens,
    }


def test_prices_per_model_including_cache_reads():
    # 1M input tokens of each kind. Cache reads are 10% on Haiku 5.5, 5% on Sonnet 5.5.
    assert abs(cost_usd(Usage("anthropic", HAIKU, cache_read_tokens=1_000_000)) - 0.01) < 1e-9
    assert abs(cost_usd(Usage("anthropic", SONNET, cache_read_tokens=1_000_000)) - 0.10) < 1e-9
    assert abs(cost_usd(Usage("anthropic", SONNET, cache_write_tokens=1_000_000)) - 2.50) < 1e-9
    assert cost_usd(Usage("ollama", "qwen3:8b", 10_000, 10_000)) == 0


def test_cache_saving_can_be_negative():
    write_only = Usage("anthropic", SONNET, cache_write_tokens=1_000_000)
    assert cache_saving_usd(write_only) < 0  # paid the 25% premium, never read it back
    reads = Usage("anthropic", SONNET, cache_read_tokens=1_000_000)
    assert abs(cache_saving_usd(reads) - 1.90) < 1e-9  # 2.00 uncached - 0.10 cached


def test_summary_by_agent_model_and_day():
    rows = [
        row("2026-11-01", "content", input_tokens=1_000_000),
        row("2026-11-01", "research", SONNET, output_tokens=100_000, web_searches=3),
        row("2026-11-03", "content", output_tokens=1_000_000),
        row("2026-11-03", "content", "fake-model", "fake", input_tokens=999),
    ]
    r = summarise(rows)
    assert r.total.calls == 4 and r.days_covered == 3
    assert abs(r.by_agent["content"].cost - 0.60) < 1e-9  # 0.10 + 0.50 + free fake
    assert abs(r.by_agent["research"].cost - (1.00 + 0.03)) < 1e-9  # tokens + 3 searches
    assert set(r.by_model) == {"anthropic:" + HAIKU, "anthropic:" + SONNET, "fake:fake-model"}
    assert list(sorted(r.by_day)) == ["2026-11-01", "2026-11-03"]
    # 1.63 over 3 calendar days (the quiet day counts) -> x30
    assert abs(r.monthly_projection - 1.63 / 3 * 30) < 1e-9


def test_filters_and_bad_rows():
    rows = [
        row("2026-11-01", "content_eval", input_tokens=1_000_000),
        row("2026-11-10", "content", input_tokens=1_000_000),
        {"junk": 1},
    ]
    assert summarise(rows, include_evals=False).total.calls == 1
    assert summarise(rows, since=date(2026, 11, 5)).total.calls == 1
    assert summarise(rows).skipped_rows == 1
    assert since_days(7, today=date(2026, 11, 25)) == date(2026, 11, 19)


def test_reads_the_real_log_format(tmp_path):
    log = tmp_path / "usage.jsonl"
    log_usage(
        Usage("anthropic", HAIKU, 500, 50, cache_read_tokens=4000, web_searches=1), "research", log
    )
    log.write_text(log.read_text() + "not json\n")
    r = summarise(read_rows(log))
    assert r.total.calls == 1 and r.total.web_searches == 1 and r.skipped_rows == 1
    assert r.total.cache_hit_rate == 4000 / 4500
    text = format_report(r, 20, 40)
    assert "By agent" in text and "research" in text and "Monthly projection" in text
    assert "under the budget" in text


def test_budget_verdict():
    assert "under" in budget_verdict(10, 20, 40)
    assert "within" in budget_verdict(30, 20, 40)
    assert "OVER" in budget_verdict(41, 20, 40)


def test_empty_log(tmp_path):
    assert (
        format_report(summarise(read_rows(tmp_path / "none.jsonl")), 20, 40)
        == "No usage logged yet."
    )


def test_log_rows_are_json_lines(tmp_path):
    log = tmp_path / "u.jsonl"
    log_usage(Usage("fake", "m"), "a", log)
    assert set(json.loads(log.read_text())) >= {"time", "agent", "model", "web_searches"}
