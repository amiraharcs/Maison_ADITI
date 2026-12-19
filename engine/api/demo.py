"""DEMO_ONLY mode: a public demo that can only ever show the demo brand(s).

Used for the temporary public link (scripts/demo-tunnel.sh). That link has no login, so the
rules are enforced by the server, not by the page:

- One ASGI middleware checks EVERY request before routing: the ?brand= query, the path
  segments, a JSON body's "brand", and the original single-brand pages. Anything that names
  a non-demo brand gets 403 before any route runs, so no brand file is ever opened for it.
- Knowledge files can't be edited (they are tracked in git, and anyone has the link).
- On PROVIDER=anthropic (paid) the app starts only with DEMO_ACCESS_CODE set. Every request
  that calls the model must then send it (X-Access-Code header), so only people you gave the
  code can spend credit.
- Model-calling requests are capped: per visitor per hour, and for everyone per day.

Why a middleware and not a check in each route: it sits in front of everything (routes
added later, static files, the old page), so there is no route that can forget it. It is one
piece of code with one set of tests. And it runs first, before any brand is loaded.
"""

from __future__ import annotations

import hmac
import json
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

from engine.config import Settings

BLOCKED = "Demo mode: only the example brand is available"
READ_ONLY = "Demo mode: editing brand knowledge is turned off"
CODE_NEEDED = "Demo mode: this needs the demo access code"
TOO_MANY_VISITOR = "Demo mode: hourly limit reached. Please try again later."
TOO_MANY_DAY = "Demo mode: today's demo limit is reached. Please try again tomorrow."
TOO_MANY_MINUTE = "Demo mode: that's a few questions in a row. Please wait a minute and try again."
TOO_MANY_VISITOR_DAY = "Demo mode: you've asked all you can for today. Please come back tomorrow."
TOO_LONG = "Demo mode: please keep messages under {n:,} characters."
# Writes: the demo link is for looking and asking only.
KEYS_LOCKED = "Keys can't be changed on the demo link"
SETTINGS_LOCKED = "Settings can't be changed on the demo link"
WRITES_OFF = "Demo mode: changes are turned off. You can look around and ask."
CODE_HEADER = b"x-access-code"
# POSTs under /api that never call the model: no code or cap needed for them.
FREE_POSTS = {"/api/login", "/api/logout"}
PAID_PROVIDERS = {"anthropic"}
# The original owner page (engine/web/app.py): one brand, fixed at start-up.
LEGACY_PATHS = {
    "/",
    "/api/login",
    "/api/logout",
    "/api/me",
    "/api/chat",
    "/api/brand-check",
    "/api/feedback",
}
MAX_BODY = 1_000_000  # bytes; a demo request never needs more


class DemoSettingsError(RuntimeError):
    pass


def check_demo_settings(settings: Settings) -> None:
    """Refuse to start a public demo that could spend paid credit."""
    code = settings.demo_access_code.get_secret_value() if settings.demo_access_code else ""
    if settings.provider in PAID_PROVIDERS and not code:
        raise DemoSettingsError(
            "DEMO_ONLY is on, but PROVIDER=anthropic and no DEMO_ACCESS_CODE is set. The demo "
            "link is public and has no login, so anyone could spend your paid Claude credit. "
            "Set DEMO_ACCESS_CODE, or start it with PROVIDER=gemini (free tier), "
            "PROVIDER=ollama (local) or PROVIDER=fake (offline)."
        )
    if not settings.demo_brands:
        raise DemoSettingsError("DEMO_ONLY is on, but DEMO_BRANDS is empty: nothing to show.")


def check_brand_folders(settings: Settings) -> None:
    """A public demo must not even have a private brand on disk: refuse to start if
    BRANDS_DIR holds any folder besides the demo brands and _template-style folders.

    The middleware already refuses requests that name one; this makes sure there is nothing
    to refuse. Only folder names are read, and the message gives a count, not the names
    (a hosting service keeps its logs)."""
    root = settings.brands_dir
    others = [
        p
        for p in (root.iterdir() if root.exists() else [])
        if p.is_dir() and not p.name.startswith(("_", ".")) and p.name not in settings.demo_brands
    ]
    if others:
        raise DemoSettingsError(
            f"DEMO_ONLY is on, but {root} holds {len(others)} other brand folder(s). A public "
            "demo must have only the demo brands on disk. Point BRANDS_DIR at a folder with "
            "just those (scripts/demo-tunnel.sh does this), or build the Docker image, whose "
            ".dockerignore leaves the others out."
        )


def startup_message(settings: Settings) -> str:
    msg = f"DEMO_ONLY on: serving {', '.join(settings.demo_brands)} only"
    if settings.demo_access_code:
        msg += ", access code required"
    return (
        msg + f", max {settings.demo_max_requests_per_visitor_hour}/visitor/hour"
        f" and {settings.demo_max_requests_per_day}/day"
    )


def calls_model(method: str, path: str) -> bool:
    """A request that may call the model (and so spend credit)."""
    return method == "POST" and path.startswith("/api/") and path not in FREE_POSTS


class RateLimiter:
    """Model-calling requests, counted per visitor (by IP) and for everyone together.

    In memory, one process: enough for a single demo server. A restart (or Render putting
    a free service to sleep) resets it; the free tier's own quota and DAILY_CALL_CAP stay.
    A refused request is not counted, so waiting is always enough to be let in again.
    """

    def __init__(
        self,
        per_visitor_hour: int,
        per_day: int,
        clock=time.time,
        per_visitor_minute: int | None = None,
        per_visitor_day: int | None = None,
    ):
        self.per_visitor_hour = per_visitor_hour
        self.per_day = per_day
        self.per_visitor_minute = per_visitor_minute
        self.per_visitor_day = per_visitor_day
        self.clock = clock
        self.visitors: dict[str, deque[float]] = {}  # request times in the last hour
        self.visitor_day: dict[str, int] = {}  # requests today, per visitor
        self.day = ""
        self.day_count = 0

    def take(self, visitor: str) -> str | None:
        """Count one request, or say why it is refused (nothing counted then)."""
        now = self.clock()
        today = datetime.fromtimestamp(now, UTC).date().isoformat()
        if today != self.day:
            self.day, self.day_count, self.visitor_day = today, 0, {}
        if self.day_count >= self.per_day:
            return TOO_MANY_DAY
        recent = self.visitors.setdefault(visitor, deque())
        while recent and recent[0] <= now - 3600:
            recent.popleft()
        if (
            self.per_visitor_day is not None
            and self.visitor_day.get(visitor, 0) >= self.per_visitor_day
        ):
            return TOO_MANY_VISITOR_DAY
        if len(recent) >= self.per_visitor_hour:
            return TOO_MANY_VISITOR
        last_minute = sum(1 for t in recent if t > now - 60)
        if self.per_visitor_minute is not None and last_minute >= self.per_visitor_minute:
            return TOO_MANY_MINUTE
        recent.append(now)
        self.visitor_day[visitor] = self.visitor_day.get(visitor, 0) + 1
        self.day_count += 1
        if len(self.visitors) > 10_000:  # forget idle visitors so memory stays bounded
            self.visitors = {k: v for k, v in self.visitors.items() if v}
        return None


def visitor_of(scope) -> str:
    """The caller's IP. Behind a proxy (Render, Cloudflare) the TCP connection comes from
    the proxy, so the visitor is the first X-Forwarded-For entry.

    Caveat: the client writes that header too. A visitor can send their own
    "X-Forwarded-For: 1.2.3.4" and the proxy only appends the real IP after it, so the
    first entry can be anything: someone determined gets a fresh per-visitor allowance
    on every request. That is why the limits that don't depend on who is asking (the
    daily request cap here, DAILY_CALL_CAP in the BudgetGuard) exist. A sturdier key is
    the entry your own proxy appended (the last one, for a single proxy)."""
    for name, value in scope.get("headers", []):
        if name == b"x-forwarded-for":
            return value.decode("latin-1").split(",")[0].strip()
    client = scope.get("client")
    return client[0] if client else "unknown"


def write_blocked(method: str, path: str) -> str | None:
    """Every request that would change something, refused on the demo link. The routes
    refuse these too (engine/api/billing.py): two independent locks, not one."""
    if not path.startswith("/api/") or method in ("GET", "HEAD", "OPTIONS"):
        return None
    if path.startswith("/api/settings/keys"):
        return KEYS_LOCKED
    if path.startswith("/api/settings/"):
        return SETTINGS_LOCKED
    if method == "PUT" and path.startswith("/api/knowledge"):
        return READ_ONLY
    if method in ("PUT", "PATCH", "DELETE"):
        return WRITES_OFF
    return None  # POSTs that only ask (ask, draft, suggest...) go on to the limits


class DemoOnlyMiddleware:
    """Pure ASGI (not Starlette's BaseHTTPMiddleware), so it can read the body once and
    hand the same bytes on to the app unchanged."""

    def __init__(
        self,
        app,
        demo_brands: list[str],
        brands_dir: Path,
        legacy_brand: str,
        access_code: str = "",
        limiter: RateLimiter | None = None,
        max_chars: int | None = None,
    ):
        self.app = app
        self.demo = set(demo_brands)
        self.brands_dir = brands_dir
        self.legacy_brand = legacy_brand
        self.access_code = access_code
        self.limiter = limiter
        self.max_chars = max_chars

    def _gate(self, scope) -> tuple[int, str] | None:
        """Access code, then caps, for requests that may call the model."""
        method, path = scope.get("method", "GET"), scope.get("path", "")
        if not calls_model(method, path):
            return None
        # The original page (LEGACY_PATHS) has its own password; the panel API has none.
        if self.access_code and path not in LEGACY_PATHS:
            sent = dict(scope.get("headers", [])).get(CODE_HEADER, b"")
            if not hmac.compare_digest(sent, self.access_code.encode()):
                return 401, CODE_NEEDED
        if self.limiter:
            refused = self.limiter.take(visitor_of(scope))
            if refused:
                return 429, refused
        return None

    def _private_folders(self) -> set[str]:
        # Folder names only: listing a directory reads no brand file.
        if not self.brands_dir.exists():
            return set()
        return {
            p.name
            for p in self.brands_dir.iterdir()
            if p.is_dir() and not p.name.startswith("_") and p.name not in self.demo
        }

    def _problem(self, scope, body: bytes) -> str | None:
        path: str = scope.get("path", "")
        method: str = scope.get("method", "GET")
        if path in LEGACY_PATHS and self.legacy_brand not in self.demo:
            return BLOCKED
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        if any(b not in self.demo for b in query.get("brand", [])):
            return BLOCKED
        if set(path.strip("/").split("/")) & self._private_folders():
            return BLOCKED
        if body:
            try:
                data = json.loads(body)
            except (ValueError, UnicodeDecodeError):
                data = None  # not JSON: the route will reject it as it always does
            if isinstance(data, dict) and "brand" in data and data["brand"] not in self.demo:
                return BLOCKED
        return write_blocked(method, path)

    def _too_long(self, body: bytes) -> str | None:
        """Any text field in a JSON body longer than DEMO_MAX_MESSAGE_CHARS."""
        if not self.max_chars or not body:
            return None
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return None
        values = data.values() if isinstance(data, dict) else []
        if any(isinstance(v, str) and len(v) > self.max_chars for v in values):
            return TOO_LONG.format(n=self.max_chars)
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Read the whole body first (bounded), so it can be checked before the app runs.
        chunks, size, more = [], 0, True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY:
                await _reply(send, 413, "Request too large.")
                return
            chunks.append(chunk)
            more = message.get("more_body", False)
        body = b"".join(chunks)

        problem = self._problem(scope, body)
        if problem:
            await _reply(send, 403, problem)
            return
        too_long = self._too_long(body)
        if too_long:
            await _reply(send, 422, too_long)
            return
        gate = self._gate(scope)
        if gate:
            await _reply(send, *gate)
            return

        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()  # after the body: wait for disconnect as usual

        await self.app(scope, replay, send)


async def _reply(send, status: int, detail: str) -> None:
    payload = json.dumps({"detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})
