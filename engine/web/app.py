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
from pathlib import Path
from typing import Literal

from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from engine.agents.agent_zero_loop import AgentZeroLoop
from engine.agents.brand_check import BrandChecker
from engine.agents.specialists import get_agents
from engine.api.demo import DemoOnlyMiddleware, check_demo_settings, startup_message
from engine.api.routes import build_router
from engine.brand import Brand, load_brand
from engine.config import Settings, get_settings
from engine.lessons import AGENTS, learn, store_for
from engine.llm import LLMProvider, Usage, get_provider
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
) -> FastAPI:
    """Build the app. Everything it needs is passed in, so tests can use a FakeProvider.

    settings: when given, the control panel's JSON API (engine/api) is mounted at /api too.
    """
    if not password:
        raise ValueError("Set WEB_PASSWORD in .env before starting the web page.")
    if settings is not None and settings.demo_only:
        check_demo_settings(settings)  # raises on the paid provider: never start like that
    expected = session_token(password)
    app = FastAPI(
        title=f"Agent Zero for {brand.config.display_name}", docs_url=None, redoc_url=None
    )
    if settings is not None and settings.demo_only:
        app.add_middleware(
            DemoOnlyMiddleware,
            demo_brands=settings.demo_brands,
            brands_dir=settings.brands_dir,
            legacy_brand=brand.config.id,
        )
        logging.getLogger("uvicorn.error").warning(startup_message(settings))

    @app.get("/health", include_in_schema=False)
    def health() -> dict:
        return {"ok": True}  # the demo start script waits for this

    checker = BrandChecker(brand, provider)

    def build_loop() -> AgentZeroLoop:
        # Prompts (lessons included) are built when agents are created.
        return AgentZeroLoop(
            brand,
            provider,
            agents=get_agents(brand, provider),
            checker=checker,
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
        app.include_router(build_router(settings, provider))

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
