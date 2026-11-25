"""Log token usage and estimated cost for every model call (ties to the S1-01 budget)."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from engine.llm import Usage

# US$ per million tokens: (input, output). Local and fake models are free.
# Cache reads cost 10% of input, cache writes 125%.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


def cost_usd(u: Usage) -> float:
    if u.provider != "anthropic" or u.model not in PRICES:
        return 0.0
    p_in, p_out = PRICES[u.model]
    return (
        u.input_tokens * p_in
        + u.cache_read_tokens * p_in * 0.1
        + u.cache_write_tokens * p_in * 1.25
        + u.output_tokens * p_out
    ) / 1_000_000


def describe(u: Usage) -> str:
    cached = f", {u.cache_read_tokens} cached" if u.cache_read_tokens else ""
    return (
        f"[{u.provider}:{u.model}] in {u.input_tokens}{cached}, out {u.output_tokens} tokens, "
        f"${cost_usd(u):.5f}"
    )


def log_usage(u: Usage, agent: str, log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "time": datetime.now(UTC).isoformat(),
        "agent": agent,
        **asdict(u),
        "cost_usd": cost_usd(u),
    }
    with log_file.open("a") as f:
        f.write(json.dumps(row) + "\n")
