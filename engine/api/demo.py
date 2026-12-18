"""DEMO_ONLY mode: a public demo that can only ever show the demo brand(s).

Used for the temporary public link (scripts/demo-tunnel.sh). That link has no login, so the
rules are enforced by the server, not by the page:

- One ASGI middleware checks EVERY request before routing: the ?brand= query, the path
  segments, a JSON body's "brand", and the original single-brand pages. Anything that names
  a non-demo brand gets 403 before any route runs, so no brand file is ever opened for it.
- Knowledge files can't be edited (they are tracked in git, and anyone has the link).
- The app refuses to start on PROVIDER=anthropic: a public link must never spend paid credit.

Why a middleware and not a check in each route: it sits in front of everything (routes
added later, static files, the old page), so there is no route that can forget it. It is one
piece of code with one set of tests. And it runs first, before any brand is loaded.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

from engine.config import Settings

BLOCKED = "Demo mode: only the example brand is available"
READ_ONLY = "Demo mode: editing brand knowledge is turned off"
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
    if settings.provider in PAID_PROVIDERS:
        raise DemoSettingsError(
            "DEMO_ONLY is on, but PROVIDER=anthropic. The demo link is public and has no "
            "login, so anyone could spend your paid Claude credit. Start it with "
            "PROVIDER=gemini (free tier), PROVIDER=ollama (local) or PROVIDER=fake (offline)."
        )
    if not settings.demo_brands:
        raise DemoSettingsError("DEMO_ONLY is on, but DEMO_BRANDS is empty: nothing to show.")


def startup_message(settings: Settings) -> str:
    return f"DEMO_ONLY on: serving {', '.join(settings.demo_brands)} only"


class DemoOnlyMiddleware:
    """Pure ASGI (not Starlette's BaseHTTPMiddleware), so it can read the body once and
    hand the same bytes on to the app unchanged."""

    def __init__(self, app, demo_brands: list[str], brands_dir: Path, legacy_brand: str):
        self.app = app
        self.demo = set(demo_brands)
        self.brands_dir = brands_dir
        self.legacy_brand = legacy_brand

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
        if method == "PUT" and path.startswith("/api/knowledge"):
            return READ_ONLY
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
