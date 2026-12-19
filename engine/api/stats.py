"""Dashboard numbers, read from the logs. Nothing here calls a model.

Two logs, both JSON lines in the usage folder (logs/ by default):
- usage.jsonl         one row per model call (engine/usage.py). Rows written by the API also
                      carry `brand` and `request`. Older rows (CLI, before the panel) have no
                      brand, so they are not counted for any brand: we don't guess.
- brand_checks.jsonl  one row per brand check the API ran: {time, brand, request, passed,
                      score}. Only outcomes, never the checked text.

Costs are recalculated from token counts with today's price table, as `engine costs` does
(engine/costs.py), so the panel and the CLI report agree.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from engine.costs import read_rows, summarise

CHECKS_LOG = "brand_checks.jsonl"

# Log labels -> the agent shown on the panel. Agent Zero owns routing and the brand check
# (the brand check is one of its skills, docs/architecture.md).
AGENT_ZERO_LABELS = ("agent_zero", "brand_check", "router", "loop", "lessons")
SPECIALIST_NAMES = ("content", "research", "competitor", "seo", "crm")


def panel_agent(label: str) -> str:
    """'content_eval' -> 'content', 'agent_zero_web' -> 'agent_zero'."""
    for name in SPECIALIST_NAMES:
        if label == name or label.startswith(name + "_"):
            return name
    if label.startswith(AGENT_ZERO_LABELS):
        return "agent_zero"
    return label


def brand_rows(log_file: Path, brand: str) -> list[dict]:
    return [r for r in read_rows(log_file) if r.get("brand") == brand]


def account_rows(log_file: Path, demo_brands: list[str] | None = None) -> list[dict]:
    """Every row (CLI calls included), or, on the demo link, only demo-brand rows: a demo
    run from the owner's Mac must not show the owner's real spending to visitors."""
    rows = read_rows(log_file)
    if demo_brands is None:
        return rows
    return [r for r in rows if r.get("brand") in demo_brands]


def request_count(rows: list[dict]) -> int:
    """API rows share one id per request; a CLI row has none, so it counts as one."""
    return len({r["request"] for r in rows if r.get("request")}) + sum(
        1 for r in rows if not r.get("request")
    )


def this_month(rows: list[dict], now: datetime | None = None) -> list[dict]:
    month = (now or datetime.now(UTC)).strftime("%Y-%m")
    return [r for r in rows if str(r.get("time", "")).startswith(month)]


def month_cost(rows: list[dict]) -> float:
    return round(summarise(rows).total.cost, 5)


def append_check(log_dir: Path, brand: str, request: str, passed: bool, score: int) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    row = {
        "time": datetime.now(UTC).isoformat(),
        "brand": brand,
        "request": request,
        "passed": passed,
        "score": score,
    }
    with (log_dir / CHECKS_LOG).open("a") as f:
        f.write(json.dumps(row) + "\n")


def pass_rate(log_dir: Path, brand: str, now: datetime | None = None) -> float | None:
    checks = this_month(brand_rows(log_dir / CHECKS_LOG, brand), now)
    if not checks:
        return None
    return round(sum(bool(c.get("passed")) for c in checks) / len(checks), 3)


def describe_row(row: dict) -> str:
    """What happened, without any content: the model and the tokens."""
    one = summarise([row]).total
    return (
        f"{row.get('model', '?')} · {row.get('input_tokens', 0)} in / "
        f"{row.get('output_tokens', 0)} out tokens · ${one.cost:.4f}"
    )
