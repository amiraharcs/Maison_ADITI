"""BudgetGuard: the one place where spending is stopped.

It wraps an LLMProvider and checks before every model call:
- this month's spend (from the usage log) against the monthly limit (panel settings);
- in DEMO_ONLY, the calls made today against DAILY_CALL_CAP (Part B2).

Why here and not in the API routes: every model call in the engine goes through a
provider (CLAUDE.md), whether it comes from the CLI, an agent inside the orchestrator, the
original chat page or the panel API. get_provider() returns guarded providers, so a route
or command added later is covered without anyone remembering to add a check. One
chokepoint also means one set of tests.

Spend comes from our own usage log (engine/usage.py), recalculated with today's price
table as `engine costs` does: the providers' own reports lag by about a day, and Gemini's
can't be read with an API key at all.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from engine.config import Settings
from engine.panel_settings import Budget, PanelStore, budget

Status = Literal["ok", "warning", "stopped"]


class LimitReached(RuntimeError):
    """A model call refused before it was made. A RuntimeError, so the CLI prints the
    message without a traceback; the API turns it into 429."""


class BudgetExceeded(LimitReached):
    def __init__(self, spent: float, limit: float):
        self.spent, self.limit = spent, limit
        super().__init__(f"Monthly limit reached (${spent:.2f} of ${limit:.2f})")


class DailyCapReached(LimitReached):
    def __init__(self) -> None:
        super().__init__("The demo has had a busy day. Try again tomorrow.")


def month_start(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).date().replace(day=1)


class SpendReader:
    """This month's spend from the usage log, re-read only when the file changed (its
    size and modification time), so checking before every call stays cheap."""

    def __init__(self, log_file: Path):
        self.log_file = log_file
        self._seen: tuple | None = None
        self._spend = 0.0

    def month_spend(self, now: datetime | None = None) -> float:
        from engine.costs import read_rows, summarise  # costs imports llm: import late

        try:
            stat = self.log_file.stat()
            key = (stat.st_size, stat.st_mtime_ns, month_start(now))
        except FileNotFoundError:
            return 0.0
        if key != self._seen:
            rows = read_rows(self.log_file)
            self._spend = summarise(rows, since=month_start(now)).total.cost
            self._seen = key
        return self._spend


def status_for(spent: float, limit: Budget) -> tuple[float, Status]:
    """(percent used, status). 'stopped' only when hard_stop is on: with it off, going
    over is a warning and calls carry on."""
    percent = round(spent / limit.monthly_limit_usd * 100, 1)
    if percent >= 100 and limit.hard_stop:
        return percent, "stopped"
    if percent >= limit.warn_at_percent:
        return percent, "warning"
    return percent, "ok"


@dataclass
class DailyCap:
    """Model calls today (UTC) across all visitors. In memory: a restart resets it, which
    is acceptable for a demo (the free tier's own daily quota is the backstop)."""

    cap: int
    clock: object = time.time
    day: str = ""
    count: int = 0

    def take(self) -> None:
        today = datetime.fromtimestamp(self.clock(), UTC).date().isoformat()  # type: ignore[operator]
        if today != self.day:
            self.day, self.count = today, 0
        if self.count >= self.cap:
            raise DailyCapReached()
        self.count += 1


@dataclass
class BudgetGuard:
    """Looks like the provider it wraps (same methods, name and model), plus checks."""

    inner: object
    settings: Settings
    store: PanelStore | None = None
    daily_cap: DailyCap | None = None
    now: object = None  # a function returning a datetime, for tests; None = real time
    spend: SpendReader = field(init=False)

    def __post_init__(self) -> None:
        self.store = self.store or PanelStore.for_settings(self.settings)
        self.spend = SpendReader(self.settings.usage_log)

    # --- what makes it look like the provider -------------------------------------
    @property
    def name(self) -> str:
        return self.inner.name  # type: ignore[attr-defined]

    @property
    def model(self) -> str:
        return self.inner.model  # type: ignore[attr-defined]

    @model.setter
    def model(self, value: str) -> None:  # e.g. the CLI's ROUTER_MODEL switch
        self.inner.model = value  # type: ignore[attr-defined]

    def __getattr__(self, attr):  # anything else (client, http, calls...): the inner one
        if attr in ("inner", "settings", "store", "daily_cap", "now", "spend"):
            raise AttributeError(attr)
        return getattr(self.inner, attr)

    # --- the checks ------------------------------------------------------------------
    def check(self) -> None:
        """Raise before a call that must not happen. Spend first: it is the money rule."""
        now = self.now() if callable(self.now) else None
        limit = budget(self.settings, self.store)
        spent = self.spend.month_spend(now)
        if status_for(spent, limit)[1] == "stopped":
            raise BudgetExceeded(spent, limit.monthly_limit_usd)
        if self.daily_cap is not None:
            self.daily_cap.take()

    def _tokens(self, max_tokens: int) -> int:
        """Demo calls get a smaller answer budget (DEMO_MAX_TOKENS), whatever the agent asks."""
        cap = getattr(self.settings, "demo_max_tokens", None)
        return min(max_tokens, cap) if self.settings.demo_only and cap else max_tokens

    def complete(self, system, messages, max_tokens: int = 4000):
        self.check()
        return self.inner.complete(system, messages, max_tokens=self._tokens(max_tokens))  # type: ignore[attr-defined]

    def complete_json(self, system, messages, schema, max_tokens: int = 4000):
        self.check()
        return self.inner.complete_json(  # type: ignore[attr-defined]
            system, messages, schema, max_tokens=self._tokens(max_tokens)
        )

    def search(self, system, prompt, max_uses: int = 5):
        self.check()
        return self.inner.search(system, prompt, max_uses=max_uses)  # type: ignore[attr-defined]

    def step(self, system, messages, tools, max_tokens: int = 4000):
        self.check()
        return self.inner.step(system, messages, tools, max_tokens=self._tokens(max_tokens))  # type: ignore[attr-defined]

    def tool_result_messages(self, results):
        return self.inner.tool_result_messages(results)  # type: ignore[attr-defined]


def guarded(provider, settings: Settings, daily_cap: DailyCap | None = None):
    """Wrap a provider once (wrapping a guarded one again changes nothing)."""
    if isinstance(provider, BudgetGuard):
        if daily_cap is not None and provider.daily_cap is None:
            provider.daily_cap = daily_cap
        return provider
    return BudgetGuard(provider, settings, daily_cap=daily_cap)
