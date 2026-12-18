"""Log token usage and estimated cost for every model call (ties to the S1-01 budget)."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from engine.llm import Usage


class Price(NamedTuple):
    """US$ per million tokens. cache_read is a multiplier on the input price, and it
    differs by model. Cache writes (5-minute TTL) cost 1.25x input on every model."""

    input: float
    output: float
    cache_read: float


# Check against the Anthropic pricing page when models or prices change.
PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(4.00, 20.00, 0.05),
    "claude-sonnet-5-5": Price(2.00, 10.00, 0.05),
    "claude-haiku-5-5": Price(0.10, 0.50, 0.10),  # prompts under 100K tokens
}
CACHE_WRITE = 1.25
# Server-side web search is billed per search, on top of tokens: US$10 per 1,000.
WEB_SEARCH_USD = 0.01


def _paid(u: Usage) -> Price | None:
    return PRICES.get(u.model) if u.provider == "anthropic" else None


def cost_usd(u: Usage) -> float:
    price = _paid(u)
    if price is None:  # local and fake models are free
        return 0.0
    tokens = (
        u.input_tokens * price.input
        + u.cache_read_tokens * price.input * price.cache_read
        + u.cache_write_tokens * price.input * CACHE_WRITE
        + u.output_tokens * price.output
    ) / 1_000_000
    return tokens + u.web_searches * WEB_SEARCH_USD


def cache_saving_usd(u: Usage) -> float:
    """What caching saved compared with sending every token uncached. Can be negative: a
    cache write costs 25% extra, and only pays off once the entry is read again."""
    price = _paid(u)
    if price is None:
        return 0.0
    saved = u.cache_read_tokens * price.input * (1 - price.cache_read)
    premium = u.cache_write_tokens * price.input * (CACHE_WRITE - 1)
    return (saved - premium) / 1_000_000


def describe(u: Usage) -> str:
    cached = f", {u.cache_read_tokens} cached" if u.cache_read_tokens else ""
    searches = f", {u.web_searches} searches" if u.web_searches else ""
    took = f", {u.seconds:.1f}s" if u.seconds else ""
    return (
        f"[{u.provider}:{u.model}] in {u.input_tokens}{cached}, out {u.output_tokens} tokens"
        f"{searches}{took}, "
        f"${cost_usd(u):.5f}"
    )


def log_usage(u: Usage, agent: str, log_file: Path, **extra: str) -> None:
    """extra: optional labels such as brand= and request= (the control panel API adds them,
    so its dashboard can count per brand and per request). Never record content here."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "time": datetime.now(UTC).isoformat(),
        "agent": agent,
        **asdict(u),
        "cost_usd": cost_usd(u),
        **extra,
    }
    with log_file.open("a") as f:
        f.write(json.dumps(row) + "\n")
