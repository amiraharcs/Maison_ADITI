"""The owner's web page: Agent Zero without a terminal (S3-06).

A small FastAPI backend and one static HTML page (engine/web/static/index.html).

- POST /api/login         password -> an HttpOnly session cookie
- POST /api/logout
- GET  /api/me            the brand's name, and whether you are signed in
- POST /api/chat          one turn of Agent Zero's tool loop (with the chat so far)
- POST /api/brand-check   score any text
- POST /api/feedback      "this is wrong": the correction becomes a saved lesson

Security, kept deliberately simple for local or private hosting:
- The API key stays on the server. The browser only ever talks to these endpoints.
- The password (WEB_PASSWORD in .env) is checked once. The cookie then holds an HMAC token
  derived from it, so there is no session store, and changing the password signs everyone
  out. The cookie is HttpOnly (page scripts can't read it) and SameSite=Strict.
- For anything beyond your own machine, put it behind HTTPS.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import sys
import time
from pathlib import Path
from typing import Literal

from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from engine.agents.agent_zero_loop import AgentZeroLoop
from engine.agents.brand_check import BrandChecker
from engine.agents.specialists import get_agents
from engine.api.billing import build_billing_router
from engine.api.demo import (
    DemoOnlyMiddleware,
    RateLimiter,
    check_brand_folders,
    check_demo_settings,
    startup_message,
)
from engine.api.routes import build_router
from engine.brand import Brand, load_brand
from engine.budget import DailyCap, LimitReached, guarded
from engine.config import Settings, get_settings
from engine.lessons import AGENTS, learn, store_for
from engine.llm import LLMProvider, Usage, get_provider
from engine.models import ModelPicker
from engine.usage import cost_usd, log_usage

STATIC = Path(__file__).parent / "static"
PANEL = Path(__file__).parent / "panel"  # the control panel (engine/web/panel/)
COOKIE = "session"
MAX_HISTORY = 20  # chat turns sent back to the model: enough context, bounded cost


def session_token(password: str) -> str:
    return hmac.new(password.encode(), b"owner-session", hashlib.sha256).hexdigest()


# --- request and response shapes ---
class Login(BaseModel):
    password: str


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[Turn] = Field(default_factory=list)


class CheckIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    use_llm: bool = True


class FeedbackIn(BaseModel):
    agent: str = "agent_zero"
    original: str = Field(min_length=1, max_length=8000)
    correction: str = Field(min_length=1, max_length=4000)


def create_app(
    brand: Brand,
    provider: LLMProvider,
    password: str,
    usage_log: Path | None = None,
    runs_dir: Path | None = None,
    settings: Settings | None = None,
    key_store=None,
    http=None,
    make_provider=None,
    clock=None,
) -> FastAPI:
    """Build the app. Everything it needs is passed in, so tests can use a FakeProvider.

    settings: when given, the control panel's JSON API (engine/api) is mounted at /api too.
    key_store, http: for the API & billing tab (engine/api/billing.py); tests pass an
    in-memory Keychain and a mocked HTTP client. None means the real ones.
    clock: for the demo limits (a function returning seconds); tests pass a fake one.
    """
    if not password:
        raise ValueError("Set WEB_PASSWORD in .env before starting the web page.")
    if settings is not None and settings.demo_only:
        check_demo_settings(settings)  # raises on the paid provider: never start like that
    expected = session_token(password)
    if settings is not None:
        # Every call this app makes goes through the BudgetGuard, even with a provider
        # handed in by a test (a provider from get_provider() is already wrapped).
        # On the demo link, one DailyCap for the whole app counts every model call, by
        # every agent and visitor (engine/budget.py).
        cap = (
            DailyCap(settings.daily_call_cap, clock=clock or time.time)
            if settings.demo_only
            else None
        )
        provider = guarded(provider, settings, daily_cap=cap)
    app = FastAPI(
        title=f"Agent Zero for {brand.config.display_name}", docs_url=None, redoc_url=None
    )

    @app.exception_handler(LimitReached)
    async def limit_reached(_request, exc: LimitReached) -> JSONResponse:
        # 429 Too Many Requests: the standard "not now" (the original chat page gets it too).
        return JSONResponse(status_code=429, content={"detail": str(exc)})

    if settings is not None and settings.demo_only:
        app.add_middleware(
            DemoOnlyMiddleware,
            demo_brands=settings.demo_brands,
            brands_dir=settings.brands_dir,
            legacy_brand=brand.config.id,
            access_code=(
                settings.demo_access_code.get_secret_value() if settings.demo_access_code else ""
            ),
            limiter=RateLimiter(
                settings.demo_max_requests_per_visitor_hour,
                settings.demo_max_requests_per_day,
                clock=clock or time.time,
                per_visitor_minute=settings.demo_max_requests_per_visitor_minute,
                per_visitor_day=settings.demo_max_requests_per_visitor_day,
            ),
            max_chars=settings.demo_max_message_chars,
        )
        logging.getLogger("uvicorn.error").warning(startup_message(settings))
    if settings is not None and settings.allowed_origin:
        # Added last, so it is the outermost layer: even a 403 or 429 from the demo checks
        # carries the CORS headers, and the other site's page can show the reason.
        # Without ALLOWED_ORIGIN there is no CORS at all: browsers then allow same-origin only.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[settings.allowed_origin.rstrip("/")],
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type", "X-Access-Code"],
        )

    @app.get("/health", include_in_schema=False)
    def health() -> dict:
        # The demo start script and Render's health check wait for this. It never loads a
        # brand or calls a model, so it is cheap and can't spend anything.
        return {"ok": True, "demo": bool(settings and settings.demo_only)}

    def picker():
        """Each agent's saved model (engine/models.py), read when the agents are built."""
        if settings is None:
            return None
        return ModelPicker(settings, provider, make=make_provider)

    pick = picker()
    checker = BrandChecker(brand, pick("brand_check") if pick else provider)

    def build_loop() -> AgentZeroLoop:
        # Prompts (lessons included) and model choices are read when agents are created.
        pick = picker()
        return AgentZeroLoop(
            brand,
            pick("agent_zero") if pick else provider,
            agents=get_agents(brand, provider, pick),
            checker=BrandChecker(brand, pick("brand_check")) if pick else checker,
            trace_dir=runs_dir,
        )

    state = {"loop": build_loop()}

    def signed_in(session: str | None = Cookie(default=None)) -> None:
        if not session or not hmac.compare_digest(session, expected):
            raise HTTPException(status_code=401, detail="Please sign in.")

    def record(usages: list[Usage], agent: str) -> float:
        if usage_log:
            for u in usages:
                log_usage(u, agent, usage_log)
        return round(sum(cost_usd(u) for u in usages), 5)

    if settings is not None:
        app.include_router(build_router(settings, provider, make_provider=make_provider))
        app.include_router(build_billing_router(settings, key_store=key_store, http=http))

        # The control panel: static files, no build step. /panel -> /panel/ so the page's
        # relative links (panel.css, panel.js) resolve inside /panel/.
        @app.get("/panel", include_in_schema=False)
        def panel_redirect() -> RedirectResponse:
            return RedirectResponse("/panel/")

        app.mount("/panel", StaticFiles(directory=PANEL, html=True), name="panel")

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.post("/api/login")
    def login(body: Login, response: Response) -> dict:
        # compare_digest takes the same time whatever the input: no timing hints.
        if not hmac.compare_digest(body.password.encode(), password.encode()):
            raise HTTPException(status_code=401, detail="That password is not right.")
        response.set_cookie(COOKIE, expected, httponly=True, samesite="strict", max_age=7 * 86400)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response) -> dict:
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(session: str | None = Cookie(default=None)) -> dict:
        ok = bool(session) and hmac.compare_digest(session or "", expected)
        return {"brand": brand.config.display_name, "signed_in": ok}

    @app.post("/api/chat", dependencies=[Depends(signed_in)])
    def chat(body: ChatIn) -> dict:
        history = [t.model_dump() for t in body.history[-MAX_HISTORY:]]
        reply = state["loop"].handle(body.message, history=history)
        by_usage = {id(u): r.agent for r in reply.results for u in r.usages}
        cost = 0.0
        for u in reply.usages:
            cost += record([u], by_usage.get(id(u), "agent_zero_web"))
        return {
            "kind": reply.kind,
            "text": reply.text,
            "steps": reply.steps,
            "run_id": reply.run_id,
            "results": [
                {
                    "agent": r.agent,
                    "text": r.output.get("text", ""),
                    "check": _check_summary(reply.checks.get(r.task_id)),
                }
                for r in reply.results
            ],
            "cost_usd": round(cost, 5),
        }

    @app.post("/api/brand-check", dependencies=[Depends(signed_in)])
    def brand_check(body: CheckIn) -> dict:
        result = checker.check(body.text, use_llm=body.use_llm)
        usages = [checker.last_usage] if result.llm_used and checker.last_usage else []
        return {**_check_summary(result), "cost_usd": record(usages, "brand_check_web")}

    @app.post("/api/feedback", dependencies=[Depends(signed_in)])
    def feedback(body: FeedbackIn) -> dict:
        if body.agent not in AGENTS:
            raise HTTPException(status_code=422, detail=f"Unknown agent {body.agent!r}.")
        lesson, usage = learn(
            provider,
            brand.config.display_name,
            body.agent,
            body.original,
            body.correction,
            store_for(brand.path),
        )
        # The new lesson must reach the very next reply: rebuild the agents' prompts.
        state["loop"] = build_loop()
        return {
            "id": lesson.id,
            "agent": lesson.agent,
            "lesson": lesson.lesson,
            "cost_usd": record([usage], "lessons"),
        }

    return app


def _check_summary(check) -> dict | None:
    if check is None:
        return None
    return {
        "passed": check.passed,
        "score": check.score,
        "failures": [f"{r.name}: {r.reason}" for r in check.rules if not r.passed],
        "fact_issues": check.fact_issues,
        "suggested_rewrite": check.suggested_rewrite,
    }


def app_from_env() -> FastAPI:
    """For `uvicorn --factory engine.web.app:app_from_env` (scripts/demo-tunnel.sh).

    Reads settings from the environment and .env, like `engine web`. In DEMO_ONLY mode:
    - the original page serves a demo brand, so no private brand is even loaded;
    - without WEB_PASSWORD a random one is used, which simply keeps that page locked.
    A setting that must not start (DEMO_ONLY on the paid provider) exits with a clear
    message instead of a traceback.
    """
    try:
        settings = get_settings()
        if settings.demo_only:
            check_demo_settings(settings)
            check_brand_folders(settings)
            if settings.brand not in settings.demo_brands:
                settings = settings.model_copy(update={"brand": settings.demo_brands[0]})
        password = settings.web_password.get_secret_value() if settings.web_password else ""
        if not password and settings.demo_only:
            password = secrets.token_urlsafe(24)
        return create_app(
            load_brand(settings.brand_dir),
            get_provider(settings),
            password,
            settings.usage_log,
            settings.runs_dir,
            settings=settings,
        )
    except (RuntimeError, ValueError, FileNotFoundError) as exc:
        print(f"\nThe server did not start: {exc}\n", file=sys.stderr)
        raise SystemExit(1) from None
