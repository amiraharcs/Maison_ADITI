"""The cost report: summarise logs/usage.jsonl by agent, model and day.

Every model call is already logged with its tokens (engine/usage.py). This module only
reads that log, so a report never costs anything to produce.

Costs are recalculated from the token counts with today's price table rather than read
from the `cost_usd` stored in each row. That way a price correction applies to the whole
history, and the report is comparable with the Anthropic Console.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from engine.llm import Usage
from engine.usage import cache_saving_usd, cost_usd

DAYS_PER_MONTH = 30


@dataclass
class Bucket:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    web_searches: int = 0
    cost: float = 0.0
    cache_saving: float = 0.0

    def add(self, u: Usage) -> None:
        self.calls += 1
        self.input_tokens += u.input_tokens
        self.output_tokens += u.output_tokens
        self.cache_read_tokens += u.cache_read_tokens
        self.cache_write_tokens += u.cache_write_tokens
        self.web_searches += u.web_searches
        self.cost += cost_usd(u)
        self.cache_saving += cache_saving_usd(u)

    @property
    def cache_hit_rate(self) -> float:
        """Share of input tokens served from the cache."""
        total = self.input_tokens + self.cache_read_tokens + self.cache_write_tokens
        return self.cache_read_tokens / total if total else 0.0


@dataclass
class CostReport:
    total: Bucket = field(default_factory=Bucket)
    by_agent: dict[str, Bucket] = field(default_factory=lambda: defaultdict(Bucket))
    by_model: dict[str, Bucket] = field(default_factory=lambda: defaultdict(Bucket))
    by_day: dict[str, Bucket] = field(default_factory=lambda: defaultdict(Bucket))
    skipped_rows: int = 0

    @property
    def days_covered(self) -> int:
        """Calendar days from the first to the last logged day, inclusive."""
        if not self.by_day:
            return 0
        days = sorted(self.by_day)
        return (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1

    @property
    def monthly_projection(self) -> float:
        """Average spend per calendar day (quiet days included) times 30."""
        days = self.days_covered
        return self.total.cost / days * DAYS_PER_MONTH if days else 0.0


def is_eval(agent: str) -> bool:
    return agent.endswith("_eval")


def read_rows(log_file: Path) -> list[dict]:
    if not log_file.exists():
        return []
    rows = []
    for line in log_file.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                rows.append({})  # counted as skipped below
    return rows


def _usage(row: dict) -> Usage:
    return Usage(
        provider=row["provider"],
        model=row["model"],
        input_tokens=row.get("input_tokens", 0),
        output_tokens=row.get("output_tokens", 0),
        cache_read_tokens=row.get("cache_read_tokens", 0),
        cache_write_tokens=row.get("cache_write_tokens", 0),
        web_searches=row.get("web_searches", 0),  # absent in rows logged before S2-04
    )


def summarise(
    rows: list[dict], since: date | None = None, include_evals: bool = True
) -> CostReport:
    report = CostReport()
    for row in rows:
        try:
            u = _usage(row)
            day = row["time"][:10]
            date.fromisoformat(day)
        except (KeyError, TypeError, ValueError):
            report.skipped_rows += 1
            continue
        if since and date.fromisoformat(day) < since:
            continue
        agent = row.get("agent", "unknown")
        if not include_evals and is_eval(agent):
            continue
        for bucket in (
            report.total,
            report.by_agent[agent],
            report.by_model[f"{u.provider}:{u.model}"],
            report.by_day[day],
        ):
            bucket.add(u)
    return report


def since_days(days: int, today: date | None = None) -> date:
    return (today or date.today()) - timedelta(days=days - 1)


def budget_verdict(projection: float, low: float, high: float) -> str:
    if projection <= low:
        return f"under the budget (${low:.0f}-{high:.0f}/month)"
    if projection <= high:
        return f"within the budget (${low:.0f}-{high:.0f}/month)"
    return f"OVER the budget (${low:.0f}-{high:.0f}/month)"


def format_report(report: CostReport, low: float, high: float) -> str:
    def table(title: str, buckets: dict[str, Bucket], sort_by_cost: bool = True) -> list[str]:
        items = sorted(buckets.items(), key=lambda kv: -kv[1].cost if sort_by_cost else kv[0])
        lines = [
            f"\n{title}",
            f"  {'':<28}{'calls':>6}{'input':>10}{'cached':>10}{'output':>9}"
            f"{'search':>7}{'cost $':>10}",
        ]
        for name, b in items:
            lines.append(
                f"  {name:<28}{b.calls:>6}{b.input_tokens:>10}{b.cache_read_tokens:>10}"
                f"{b.output_tokens:>9}{b.web_searches:>7}{b.cost:>10.4f}"
            )
        return lines

    t = report.total
    if not t.calls:
        return "No usage logged yet."
    lines = [
        f"{t.calls} calls over {report.days_covered} day(s): ${t.cost:.4f}",
        *table("By agent", report.by_agent),
        *table("By model", report.by_model),
        *table("By day", report.by_day, sort_by_cost=False),
        "",
        f"Cache: {t.cache_read_tokens} tokens read from cache "
        f"({t.cache_hit_rate:.0%} of input), {t.cache_write_tokens} written, "
        f"estimated saving ${t.cache_saving:.4f}",
        f"Monthly projection: ${report.monthly_projection:.2f}, "
        f"{budget_verdict(report.monthly_projection, low, high)}",
    ]
    if report.skipped_rows:
        lines.append(f"({report.skipped_rows} unreadable log rows skipped)")
    return "\n".join(lines)
