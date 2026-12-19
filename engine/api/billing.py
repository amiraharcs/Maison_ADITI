"""The API & billing tab's endpoints (/api/settings/*, /api/usage/history*, /api/usage/provider).

Account-level, not per brand: one set of keys, one monthly limit and one bill cover every
brand. Nothing here calls a model.

DEMO_ONLY (the public demo link) makes all of it read-only, enforced here with 403 (and
again by the demo middleware, engine/api/demo.py): hiding buttons in the page is not a
security boundary, since anyone can send the request by hand.
"""

from __future__ import annotations

import csv
import io
import json
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from engine.api import stats
from engine.api.demo import KEYS_LOCKED, SETTINGS_LOCKED
from engine.config import Settings
from engine.costs import summarise
from engine.models import (
    AGENTS,
    ModelOption,
    PanelAgent,
    choice_for,
    default_choice,
    is_option,
    options,
    stored_choice,
)
from engine.panel_settings import Budget, ModelChoice, PanelStore, budget
from engine.secrets import (
    ANTHROPIC_API,
    ANTHROPIC_VERSION,
    PROVIDERS,
    KeyStore,
    KeyStoreError,
    check_key,
    http_client,
)

PROVIDER_CACHE_SECONDS = 600  # 10 minutes: the report changes once a day at most
PROVIDER_NOTE = (
    "Anthropic's cost report lags about a day and stops at the last UTC midnight, so "
    "today (UTC) is never included. It covers the whole organization; our log covers "
    "this engine only, so other apps on the same account show up as a difference."
)
GroupBy = Literal["day", "agent", "model"]


class BudgetOut(Budget):
    saved: bool  # False: nothing saved yet, so this is MONTHLY_BUDGET_USD from config
    currency: str = "USD"  # the usage log's currency (see engine/panel_settings.Budget)


class AgentModelOut(BaseModel):
    agent: str
    provider: str
    model: str
    saved: bool  # False: the configured default from .env
    in_use: bool  # False under PROVIDER=fake: saved, but every agent runs offline
    options: list[ModelOption]
    prices: str = "estimated"  # from engine/usage.PRICES, not a quote from the provider


class ModelIn(BaseModel):
    agent: PanelAgent
    provider: str
    model: str


class HistoryRow(BaseModel):
    key: str
    requests: int
    input_tokens: int
    output_tokens: int
    cost_usd: float


class HistoryOut(BaseModel):
    days: int
    group_by: GroupBy
    rows: list[HistoryRow]
    total: HistoryRow


class ProviderDay(BaseModel):
    date: str
    provider_cost_usd: float
    our_log_usd: float


class ProviderCheck(BaseModel):
    available: bool
    reason: str | None = None
    month: str | None = None
    days: list[ProviderDay] = []
    provider_total_usd: float | None = None
    our_total_usd: float | None = None
    difference_percent: float | None = None  # (provider - ours) / provider
    note: str = PROVIDER_NOTE


def group_key(row: dict, group_by: str) -> str:
    if group_by == "day":
        return row["time"][:10]
    if group_by == "agent":
        return stats.panel_agent(row.get("agent", ""))
    return f"{row.get('provider', '?')}:{row.get('model', '?')}"


def history(rows: list[dict], days: int, group_by: str, today: date) -> HistoryOut:
    """Group the log's last `days` days. By day, every day is listed (quiet days at 0), so
    a chart shows gaps honestly; by agent or model, the most expensive comes first."""
    since = today - timedelta(days=days - 1)
    recent = [
        r for r in rows if isinstance(r.get("time"), str) and r["time"][:10] >= since.isoformat()
    ]
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in recent:
        groups[group_key(r, group_by)].append(r)
    if group_by == "day":
        for i in range(days):
            groups.setdefault((since + timedelta(days=i)).isoformat(), [])

    def row(key: str, items: list[dict]) -> HistoryRow:
        b = summarise(items).total
        return HistoryRow(
            key=key,
            requests=stats.request_count(items),
            input_tokens=b.input_tokens + b.cache_read_tokens + b.cache_write_tokens,
            output_tokens=b.output_tokens,
            cost_usd=round(b.cost, 6),
        )

    out = [row(k, v) for k, v in groups.items()]
    out.sort(key=(lambda r: r.key) if group_by == "day" else (lambda r: (-r.cost_usd, r.key)))
    return HistoryOut(days=days, group_by=group_by, rows=out, total=row("total", recent))  # type: ignore[arg-type]


def month_range(month: str, today: date) -> tuple[date, date]:
    """[first day, end) for the report: the end is the next month's first day, or today
    (UTC midnight) for the current month, since the report stops there."""
    try:
        start = datetime.strptime(month, "%Y-%m").date()
    except ValueError:
        raise HTTPException(status_code=422, detail="month must look like 2026-12.") from None
    if start > today:
        raise HTTPException(status_code=422, detail="That month hasn't started yet.")
    following = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, min(following, today)


def fetch_cost_report(http, admin_key: str, start: date, end: date) -> dict[str, float]:
    """Daily US$ from GET /v1/organizations/cost_report, following next_page while
    has_more. `amount` is a decimal string in cents. Raises RuntimeError on a non-200."""
    by_day: dict[str, float] = defaultdict(float)
    params: dict[str, Any] = {
        "starting_at": f"{start}T00:00:00Z",
        "ending_at": f"{end}T00:00:00Z",
        "bucket_width": "1d",
        "limit": 31,
    }
    for _ in range(50):  # a month is one page; the bound only stops a misbehaving loop
        response = http.get(
            f"{ANTHROPIC_API}/v1/organizations/cost_report",
            params=params,
            headers={"x-api-key": admin_key, "anthropic-version": ANTHROPIC_VERSION},
            timeout=20,
        )
        if response.status_code != 200:
            raise RuntimeError(f"Anthropic answered {response.status_code} for the cost report.")
        page = response.json()
        for bucket in page.get("data", []):
            day = str(bucket.get("starting_at", ""))[:10]
            for result in bucket.get("results", []):
                by_day[day] += float(result.get("amount") or 0) / 100  # cents -> US$
        if not page.get("has_more") or not page.get("next_page"):
            break
        params["page"] = page["next_page"]
    return dict(by_day)


class KeyStatusOut(BaseModel):
    provider: str
    is_set: bool
    masked: str | None = None
    source: str | None = None
    added_at: str | None = None
    last_check_ok: bool | None = None


def build_billing_router(
    settings: Settings,
    key_store: KeyStore | None = None,
    http=None,
    clock=time.time,
) -> APIRouter:
    """http: the HTTP client for key checks and provider reports (an httpx2.Client).
    Tests pass one with a MockTransport, so no real request is ever made."""
    router = APIRouter(prefix="/api", tags=["billing"])
    keys = key_store or KeyStore(settings)
    store = PanelStore.for_settings(settings)
    clients: dict[str, Any] = {"http": http}

    def web():
        if clients["http"] is None:
            clients["http"] = http_client()
        return clients["http"]

    def writable(message: str) -> None:
        if settings.demo_only:
            raise HTTPException(status_code=403, detail=message)

    def status_out(provider: str) -> KeyStatusOut:
        s = keys.status(provider)  # type: ignore[arg-type]
        if settings.demo_only:  # the demo link learns only whether a key exists
            return KeyStatusOut(provider=provider, is_set=s.is_set)
        return KeyStatusOut(**s.__dict__)

    def known(provider: str) -> str:
        if provider not in PROVIDERS:
            raise HTTPException(
                status_code=404, detail=f"Unknown provider. Use one of: {', '.join(PROVIDERS)}."
            )
        return provider

    @router.get("/settings/info")
    def info() -> dict:
        """What the page needs to draw itself honestly (it hides what the server refuses)."""
        return {
            "demo_only": settings.demo_only,
            "currency": "USD",
            "keychain": keys.keychain_available() and not settings.demo_only,
            "offline": settings.provider == "fake",
        }

    # --- keys -------------------------------------------------------------------------
    @router.get("/settings/keys", response_model=list[KeyStatusOut])
    def list_keys() -> list[KeyStatusOut]:
        return [status_out(p) for p in PROVIDERS]

    @router.post("/settings/keys", response_model=KeyStatusOut)
    async def add_key(request: Request) -> KeyStatusOut:
        """{provider, key}. The body is parsed by hand, not by a Pydantic model: FastAPI's
        422 errors echo the input back, and the input here is a secret."""
        writable(KEYS_LOCKED)
        try:
            body = json.loads(await request.body())
            provider, key = body["provider"], body["key"]
            if not isinstance(provider, str) or not isinstance(key, str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise HTTPException(status_code=422, detail="Send JSON: {provider, key}.") from None
        known(provider)
        key = key.strip()
        problem = check_key(provider, key, web())  # type: ignore[arg-type]
        if problem:
            raise HTTPException(status_code=400, detail=f"Not saved: {problem}")
        try:
            keys.set(provider, key)  # type: ignore[arg-type]
        except KeyStoreError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return status_out(provider)

    @router.delete("/settings/keys/{provider}", response_model=KeyStatusOut)
    def remove_key(provider: str) -> KeyStatusOut:
        writable(KEYS_LOCKED)
        keys.delete(known(provider))  # type: ignore[arg-type]
        return status_out(provider)

    # --- spending limit ------------------------------------------------------------------
    @router.get("/settings/budget", response_model=BudgetOut)
    def get_budget() -> BudgetOut:
        saved = store.load().budget
        return BudgetOut(**budget(settings, store).model_dump(), saved=saved is not None)

    @router.put("/settings/budget", response_model=BudgetOut)
    def put_budget(body: Budget) -> BudgetOut:
        """Pydantic checks it (limit > 0, warn 1-100) before anything is saved. The
        BudgetGuard reads it on the very next model call: no restart needed."""
        writable(SETTINGS_LOCKED)
        store.update(lambda s: setattr(s, "budget", body))
        return BudgetOut(**body.model_dump(), saved=True)

    # --- models per agent -----------------------------------------------------------------
    def agent_model(agent: str) -> AgentModelOut:
        stored = stored_choice(settings, agent, store)
        shown = stored or default_choice(settings)
        return AgentModelOut(
            agent=agent,
            provider=shown.provider,
            model=shown.model,
            saved=stored is not None,
            in_use=choice_for(settings, agent, store) == shown,
            options=options(settings),
        )

    @router.get("/settings/models", response_model=list[AgentModelOut])
    def list_models() -> list[AgentModelOut]:
        return [agent_model(a) for a in AGENTS]

    @router.put("/settings/models", response_model=AgentModelOut)
    def put_model(body: ModelIn) -> AgentModelOut:
        """Only a listed option is accepted. Choosing the default removes the saved entry,
        so the agent follows .env again. Agents read it the next time they are built."""
        writable(SETTINGS_LOCKED)
        choice = ModelChoice(provider=body.provider, model=body.model)
        if not is_option(settings, choice):
            raise HTTPException(
                status_code=422,
                detail=f"{body.provider} / {body.model} is not an option. "
                "Pick one from GET /api/settings/models.",
            )

        def save(s) -> None:
            if choice == default_choice(settings):
                s.models.pop(body.agent, None)
            else:
                s.models[body.agent] = choice

        store.update(save)
        return agent_model(body.agent)

    # --- usage history (our own log) -----------------------------------------------------
    def log_rows() -> list[dict]:
        return stats.account_rows(
            settings.usage_log, settings.demo_brands if settings.demo_only else None
        )

    def today() -> date:
        return datetime.fromtimestamp(clock(), UTC).date()

    @router.get("/usage/history", response_model=HistoryOut)
    def usage_history(
        days: int = Query(30, ge=1, le=366), group_by: Annotated[GroupBy, Query()] = "day"
    ) -> HistoryOut:
        return history(log_rows(), days, group_by, today())

    @router.get("/usage/history.csv")
    def usage_history_csv(
        days: int = Query(30, ge=1, le=366), group_by: Annotated[GroupBy, Query()] = "day"
    ) -> Response:
        data = history(log_rows(), days, group_by, today())
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow([group_by, "requests", "input_tokens", "output_tokens", "cost_usd"])
        for r in [*data.rows, data.total]:
            writer.writerow(
                [r.key, r.requests, r.input_tokens, r.output_tokens, f"{r.cost_usd:.6f}"]
            )
        name = f"usage-by-{group_by}-{days}d.csv"
        return Response(
            out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    # --- provider cross-check (Anthropic admin key only) ----------------------------------
    cache: dict[str, tuple[float, ProviderCheck]] = {}

    @router.get("/usage/provider", response_model=ProviderCheck)
    def usage_provider(month: str | None = Query(None)) -> ProviderCheck:
        if settings.demo_only:
            # Even with an admin key in this Mac's Keychain, the organization's costs are
            # not for visitors to the demo link.
            return ProviderCheck(available=False, reason="Not available on the demo link.")
        admin = keys.get("anthropic_admin")
        if not admin:
            return ProviderCheck(
                available=False,
                reason="Add an Anthropic admin key (sk-ant-admin01-...) to compare our log "
                "with Anthropic's cost report. Only a Console organization admin can create one.",
            )
        now = today()
        month = month or now.strftime("%Y-%m")
        start, end = month_range(month, now)
        hit = cache.get(month)
        if hit and clock() - hit[0] < PROVIDER_CACHE_SECONDS:
            return hit[1]
        try:
            theirs = fetch_cost_report(web(), admin, start, end) if end > start else {}
        except Exception as exc:  # an error is shown but not cached: the next look retries
            reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            return ProviderCheck(available=False, month=month, reason=f"Couldn't read it: {reason}")
        # Ours: Claude calls only (that is all Anthropic bills), on the same UTC days.
        ours: dict[str, float] = defaultdict(float)
        for r in stats.account_rows(settings.usage_log):
            if r.get("provider") == "anthropic" and str(r.get("time", ""))[:7] == month:
                ours[r["time"][:10]] += summarise([r]).total.cost
        day_list = [
            ProviderDay(
                date=(d := (start + timedelta(days=i)).isoformat()),
                provider_cost_usd=round(theirs.get(d, 0.0), 4),
                our_log_usd=round(ours.get(d, 0.0), 4),
            )
            for i in range((end - start).days)
        ]
        total_theirs = round(sum(d.provider_cost_usd for d in day_list), 4)
        total_ours = round(sum(d.our_log_usd for d in day_list), 4)
        result = ProviderCheck(
            available=True,
            month=month,
            days=day_list,
            provider_total_usd=total_theirs,
            our_total_usd=total_ours,
            difference_percent=(
                round((total_theirs - total_ours) / total_theirs * 100, 1) if total_theirs else None
            ),
        )
        cache[month] = (clock(), result)
        return result

    return router
