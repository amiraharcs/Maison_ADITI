"""The control panel API: one APIRouter, mounted at /api by engine/web/app.py.

Unlike the original owner page (one brand, fixed at start-up), every endpoint here names
its brand (?brand=<id>), so one server can show several brands side by side. A brand is
any folder under brands/ with a brand.yaml, except _template.

Everything the router needs (settings, the model provider) is passed to build_router, so
tests can hand it a temporary brands folder, a temporary log and a FakeProvider.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query

from engine.agents.agent_zero import AgentZero
from engine.agents.brand_check import BrandChecker
from engine.agents.crm import CRMAgent
from engine.agents.orchestrator import Orchestrator
from engine.agents.research import ResearchAgent
from engine.agents.router import LLMRouter
from engine.agents.specialists import SPECIALISTS, get_agents
from engine.api import knowledge, reports, stats
from engine.api.ask import AskIn, AskOut, FixedRouter, call_agents, to_response
from engine.api.schemas import (
    ActivityOut,
    AgentOut,
    BrandOut,
    ClientOut,
    DraftIn,
    DraftOut,
    KnowledgeFileOut,
    ReportDetail,
    ReportOut,
    ReportPatch,
    SuggestIn,
    SuggestOut,
    UsageSummary,
)
from engine.brand import Brand, BrandConfig, load_brand
from engine.budget import LimitReached, status_for
from engine.clients import ClientStore, YamlClientStore
from engine.config import Settings
from engine.contracts import Task
from engine.costs import read_rows
from engine.llm import LLMProvider, Usage
from engine.models import ModelPicker, choice_for
from engine.panel_settings import budget
from engine.usage import log_usage

PAID_ONLY = "Private brand data only runs on the paid Claude provider."

BRAND_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
CLIENT_ID = re.compile(r"^[A-Za-z0-9-]{1,40}$")

AGENT_ZERO_ROLE = (
    "Manager and brand guardian: answers brand questions, routes work to the specialists "
    "and checks every client-facing output."
)
PANEL_AGENTS = ("agent_zero", "content", "research", "competitor", "seo", "crm")
# Built and tested on fictional records only, until the owner settles the record format.
PROVISIONAL = {"crm"}


@dataclass
class Brands:
    """Finds and loads brand folders. One place, so every route checks ids the same way."""

    settings: Settings

    @property
    def root(self) -> Path:
        return self.settings.brands_dir

    def ids(self) -> list[str]:
        if not self.root.exists():
            return []
        found = sorted(
            p.name
            for p in self.root.iterdir()
            if p.is_dir() and not p.name.startswith("_") and (p / "brand.yaml").exists()
        )
        # In DEMO_ONLY mode other brands don't exist, as far as the API is concerned.
        # (The middleware in engine/api/demo.py already refused any request naming one.)
        return [b for b in found if self.is_demo(b)] if self.settings.demo_only else found

    def is_demo(self, brand_id: str) -> bool:
        return brand_id in self.settings.demo_brands

    def path(self, brand_id: str) -> Path:
        # The pattern check comes first: an id like "../x" never reaches the file system.
        if not BRAND_ID.match(brand_id) or brand_id not in self.ids():
            raise HTTPException(
                status_code=404,
                detail=f"Unknown brand {brand_id!r}. Pick one from GET /api/brands.",
            )
        return self.root / brand_id

    def load(self, brand_id: str) -> Brand:
        return load_brand(self.path(brand_id))

    def config(self, brand_id: str) -> BrandConfig:
        import yaml

        data = yaml.safe_load((self.path(brand_id) / "brand.yaml").read_text())
        return BrandConfig(**data)


@contextmanager
def model_errors() -> Iterator[None]:
    """Model back-end problems become calm HTTP errors with the engine's own message."""
    try:
        yield
    except LimitReached as exc:  # the monthly limit or the demo's daily cap (engine/budget.py)
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except NotImplementedError as exc:  # e.g. web search on Ollama
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except RuntimeError as exc:  # e.g. Gemini overloaded, a refusal, a missing key
        raise HTTPException(status_code=502, detail=f"The model failed: {exc}") from exc


def client_out(record) -> ClientOut:
    last = max((i.date for i in record.interactions), default=None)
    return ClientOut(**record.model_dump(), last_interaction=last)


def build_router(
    settings: Settings,
    provider: LLMProvider,
    client_store: Callable[[Path], ClientStore] = YamlClientStore,
    make_provider: Callable[[Settings], LLMProvider] | None = None,
) -> APIRouter:
    """client_store: how to open a brand's client records. Swap it to plug in another CRM.
    make_provider: builds the provider for an agent's saved model (engine/models.py);
    None means engine.llm.raw_provider. Tests pass a fake."""
    router = APIRouter(prefix="/api", tags=["panel"])
    brands = Brands(settings)
    log = settings.usage_log

    def picker() -> ModelPicker:
        """Read the saved models now, so a change in the panel applies to this request."""
        return ModelPicker(
            settings, provider, make=make_provider, daily_cap=getattr(provider, "daily_cap", None)
        )

    def guard_private(brand_id: str) -> None:
        """Call before anything sends brand data to a model. The configured provider, the live
        one and every agent's saved choice are checked, so no route can slip past: if any
        agent could run on a free tier, private brand data stays home."""
        free = set(settings.free_providers)
        in_use = {settings.provider, provider.name} | picker().providers_in_use()
        if in_use & free and not brands.is_demo(brand_id):
            raise HTTPException(status_code=403, detail=PAID_ONLY)

    def record(brand_id: str, calls: list[tuple[str, Usage]]) -> str:
        """Log every call, like the CLI, plus the brand and one id for the whole request."""
        request = uuid.uuid4().hex[:12]
        for agent, u in calls:
            log_usage(u, agent, log, brand=brand_id, request=request)
        return request

    @router.get("/brands", response_model=list[BrandOut])
    def list_brands() -> list[BrandOut]:
        return [
            BrandOut(id=b, name=brands.config(b).display_name, is_demo=brands.is_demo(b))
            for b in brands.ids()
        ]

    @router.get("/agents", response_model=list[AgentOut])
    def list_agents(brand: str = Query(...)) -> list[AgentOut]:
        brands.path(brand)  # 404 for an unknown brand
        rows = stats.brand_rows(log, brand)
        month = stats.this_month(rows)
        out = []
        for name in PANEL_AGENTS:
            mine = [r for r in rows if stats.panel_agent(r.get("agent", "")) == name]
            mine_month = [r for r in month if stats.panel_agent(r.get("agent", "")) == name]
            out.append(
                AgentOut(
                    name=name,
                    role=AGENT_ZERO_ROLE if name == "agent_zero" else SPECIALISTS[name],
                    model=choice_for(settings, name).model,
                    status="provisional" if name in PROVISIONAL else "ready",
                    last_run=max((r["time"] for r in mine if "time" in r), default=None),
                    cost_month_usd=stats.month_cost(mine_month) if mine_month else None,
                )
            )
        return out

    @router.get("/usage/summary", response_model=UsageSummary)
    def usage_summary(brand: str | None = Query(None)) -> UsageSummary:
        demo = settings.demo_brands if settings.demo_only else None
        account = stats.this_month(stats.account_rows(log, demo))
        if brand is not None:
            brands.path(brand)
            month = stats.this_month(stats.brand_rows(log, brand))
            requests = len({r["request"] for r in month if r.get("request")}) or None
        else:
            month = account
            requests = stats.request_count(month) or None
        spend = stats.month_cost(month) if month else None
        limit = budget(settings)
        percent, status = status_for(stats.month_cost(account) if account else 0.0, limit)
        return UsageSummary(
            month_spend_usd=spend,
            budget_usd=limit.monthly_limit_usd,
            requests=requests,
            brand_check_pass_rate=stats.pass_rate(settings.usage_dir, brand) if brand else None,
            avg_cost_usd=round(spend / requests, 5) if spend is not None and requests else None,
            limit_usd=limit.monthly_limit_usd,
            warn_at_percent=limit.warn_at_percent,
            hard_stop=limit.hard_stop,
            percent_used=percent if account else None,
            status=status,
        )

    @router.get("/activity", response_model=list[ActivityOut])
    def activity(brand: str = Query(...), limit: int = Query(10, ge=1, le=100)) -> list:
        brands.path(brand)
        rows = [r for r in read_rows(log) if r.get("brand") == brand and "time" in r]
        rows.sort(key=lambda r: r["time"], reverse=True)
        return [
            ActivityOut(
                agent=stats.panel_agent(r.get("agent", "")),
                what=stats.describe_row(r),
                time=r["time"],
            )
            for r in rows[:limit]
        ]

    @router.post("/ask", response_model=AskOut)
    def ask(body: AskIn) -> AskOut:
        brands.path(body.brand)  # 404 first: an unknown brand is not a safety question
        guard_private(body.brand)
        brand = brands.load(body.brand)
        pick = picker()
        zero = pick("agent_zero")
        checker = BrandChecker(brand, pick("brand_check"))
        orchestrator = Orchestrator(
            answerer=AgentZero(brand, zero),
            router=LLMRouter(brand, zero) if body.route == "auto" else FixedRouter(body.route),
            checker=checker,
            agents=get_agents(brand, provider, pick),
        )
        with model_errors():
            reply = orchestrator.handle(body.message)
        request = record(body.brand, call_agents(reply))  # type: ignore[arg-type]
        for check in reply.checks.values():
            stats.append_check(settings.usage_dir, body.brand, request, check.passed, check.score)
        return to_response(reply)

    # --- knowledge ---
    @router.get("/knowledge", response_model=list[KnowledgeFileOut])
    def knowledge_files(brand: str = Query(...)) -> list[dict]:
        return knowledge.summaries(brands.path(brand), settings.brands_dir)

    @router.post("/knowledge/draft", response_model=DraftOut)
    def knowledge_draft(body: DraftIn) -> DraftOut:
        """The research agent proposes one entry from pasted notes. Nothing is saved."""
        path = brands.path(body.brand)
        guard_private(body.brand)
        agent = ResearchAgent(brands.load(body.brand), picker()("research"))
        with model_errors():
            draft = agent.ask_json(
                knowledge.draft_prompt(body.text), knowledge.EntryDraft, max_tokens=1500
            )
        record(body.brand, [("research", u) for u in agent.usages])
        file = f"{draft.area}.yaml"
        entry = knowledge.to_entry(draft)
        errors = knowledge.check_draft(path, settings.brands_dir, file, entry)
        return DraftOut(file=file, entry=entry, valid=not errors, errors=errors)

    @router.get("/knowledge/{file}")
    def knowledge_file(file: str, brand: str = Query(...)) -> dict:
        return knowledge.read(brands.path(brand), file)

    @router.put("/knowledge/{file}")
    def save_knowledge(
        file: str, data: Annotated[dict[str, Any], Body()], brand: str = Query(...)
    ) -> dict:
        knowledge.write(brands.path(brand), settings.brands_dir, file, data)
        return {"ok": True, "file": file}

    # --- reports ---
    @router.get("/reports", response_model=list[ReportOut])
    def report_list(brand: str = Query(...)) -> list[dict]:
        return reports.listing(brands.path(brand))

    @router.get("/reports/{report_id}", response_model=ReportDetail)
    def report_detail(report_id: str, brand: str = Query(...)) -> dict:
        return reports.detail(brands.path(brand), report_id)

    @router.patch("/reports/{report_id}", response_model=ReportDetail)
    def report_status(report_id: str, body: ReportPatch, brand: str = Query(...)) -> dict:
        return reports.set_status(brands.path(brand), report_id, body.status)

    # --- clients (PROVISIONAL) ---
    def store(brand: str) -> ClientStore:
        return client_store(brands.path(brand))

    def find(brand: str, client_id: str):
        found = store(brand).get(client_id) if CLIENT_ID.match(client_id) else None
        if found is None:
            raise HTTPException(status_code=404, detail=f"No client {client_id!r}.")
        return found

    @router.get("/clients", response_model=list[ClientOut])
    def client_list(brand: str = Query(...)) -> list[ClientOut]:
        return [client_out(r) for r in store(brand).list()]

    @router.get("/clients/{client_id}", response_model=ClientOut)
    def client_detail(client_id: str, brand: str = Query(...)) -> ClientOut:
        return client_out(find(brand, client_id))

    @router.post("/clients/{client_id}/suggest", response_model=SuggestOut)
    def client_suggest(
        client_id: str, brand: str = Query(...), body: SuggestIn | None = None
    ) -> SuggestOut:
        """The CRM agent's next step and draft. It drafts only: nothing is ever sent."""
        body = body or SuggestIn()
        brands.path(brand)
        guard_private(brand)
        client = find(brand, client_id)
        pick = picker()
        loaded = brands.load(brand)
        agent = CRMAgent(loaded, pick("crm"), BrandChecker(loaded, pick("brand_check")))
        context: dict[str, Any] = {"client_record": client}
        if body.today:
            context["today"] = body.today
        with model_errors():
            result = agent.run(
                Task(task_id=client_id, agent="crm", goal=body.goal, context=context)
            )
        # Only token counts are logged: no name, no id, no record content.
        request = record(brand, [("crm", u) for u in result.usages])
        out = result.output
        check = out.get("brand_check")
        if check:
            stats.append_check(settings.usage_dir, brand, request, check["passed"], check["score"])
        return SuggestOut(
            summary=out["summary"],
            context=out["context"],
            next_action=out["next_action"],
            timing=out["timing"],
            channel=out["channel"] or "none",
            draft_message=out["draft_message"],
            cautions=out["cautions"],
            brand_score=check["score"] if check else None,
            brand_passed=check["passed"] if check else None,
        )

    return router
