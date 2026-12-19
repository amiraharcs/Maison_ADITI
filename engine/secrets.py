"""API keys: the Keychain first, environment variables (or .env) as the fallback.

Why the Keychain beats a file such as .env:
- It is encrypted on disk and unlocked by your macOS login; a copied file is just text.
- macOS asks before another app reads an item, so a stray script can't quietly take it.
- It lives outside the repo: no `git add .`, zip, backup of the folder or screen share of
  an editor can leak it.

`keyring` is the cross-platform library for this: on macOS it is the Keychain. In a
container (Render) there is no Keychain at all, so every read falls back to the
environment, which is how hosting services hand secrets to an app. The Dockerfile sets
PYTHON_KEYRING_BACKEND to keyring's "fail" backend, so this happens cleanly and at once.

The rules for a key, wherever it is used:
- it is never returned, logged or printed: responses carry `masked` (a known prefix and
  the last 4 characters);
- it is saved only after a free call proves it works (check_key).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from engine.config import Settings
from engine.panel_settings import KeyMeta, PanelStore

log = logging.getLogger(__name__)

SERVICE = "agent-zero-engine"
KeyProvider = Literal["anthropic", "anthropic_admin", "gemini"]
PROVIDERS: tuple[KeyProvider, ...] = ("anthropic", "anthropic_admin", "gemini")
# The env var (Settings field) each one falls back to.
ENV_FIELD = {
    "anthropic": "anthropic_api_key",
    "anthropic_admin": "anthropic_admin_key",
    "gemini": "google_api_key",
}
ENV_NAME = {
    "anthropic": "ANTHROPIC_API_KEY",
    "anthropic_admin": "ANTHROPIC_ADMIN_KEY",
    "gemini": "GOOGLE_API_KEY",
}
# Public prefixes, safe to show: they say what kind of key it is, nothing more.
PREFIXES = ("sk-ant-admin01-", "sk-ant-api03-", "sk-ant-", "AIza")
ANTHROPIC_API = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT = 15.0


class KeyStoreError(RuntimeError):
    """The Keychain can't be written here (a container has none)."""


def mask(key: str) -> str:
    """'sk-ant-api03-…a1b2': the kind of key and its last 4 characters, never more."""
    if len(key) < 16:
        return "…"  # too short to reveal even 4 characters safely
    prefix = next((p for p in PREFIXES if key.startswith(p)), "")
    return f"{prefix}…{key[-4:]}"


@dataclass
class KeyStatus:
    provider: str
    is_set: bool
    masked: str | None
    source: Literal["keychain", "env"] | None
    added_at: str | None
    last_check_ok: bool | None


class KeyStore:
    """backend: a keyring backend object. None means the system one (the Keychain on a
    Mac); tests pass an in-memory backend so they never touch the real Keychain."""

    def __init__(self, settings: Settings, backend=None, store: PanelStore | None = None):
        self.settings = settings
        self.backend = backend
        self.store = store or PanelStore.for_settings(settings)

    def _keyring(self):
        if self.backend is not None:
            return self.backend
        import keyring

        return keyring.get_keyring()

    def _from_keychain(self, provider: str) -> str | None:
        try:
            return self._keyring().get_password(SERVICE, provider) or None
        except Exception as exc:  # no Keychain (a container), or it is locked
            # Only the exception's type is logged: its text could name the item.
            log.debug("Keychain unavailable for reading (%s)", type(exc).__name__)
            return None

    def _from_env(self, provider: str) -> str | None:
        value = getattr(self.settings, ENV_FIELD[provider])
        if value is None:
            return None
        return value.get_secret_value().strip() or None  # KEY= (empty) counts as unset

    def keychain_available(self) -> bool:
        """Can this machine keep keys at all? (A container can't.) A harmless read of an
        item that needn't exist tells us, without changing anything."""
        try:
            self._keyring().get_password(SERVICE, "availability-check")
        except Exception:
            return False
        name = type(self._keyring()).__module__
        return not name.endswith((".fail", ".null"))

    def get(self, provider: KeyProvider) -> str | None:
        return self._from_keychain(provider) or self._from_env(provider)

    def source(self, provider: KeyProvider) -> Literal["keychain", "env"] | None:
        if self._from_keychain(provider):
            return "keychain"
        return "env" if self._from_env(provider) else None

    def set(self, provider: KeyProvider, key: str) -> None:
        try:
            self._keyring().set_password(SERVICE, provider, key)
            stored = self._keyring().get_password(SERVICE, provider)
        except Exception:
            # from None: the original error is dropped, in case its text names the item.
            raise KeyStoreError(self._no_keychain(provider)) from None
        if stored != key:  # e.g. keyring's "null" backend accepts and forgets
            raise KeyStoreError(self._no_keychain(provider))
        meta = KeyMeta(added_at=datetime.now(UTC).isoformat(timespec="seconds"), last_check_ok=True)
        self.store.update(lambda s: s.keys.__setitem__(provider, meta))

    def delete(self, provider: KeyProvider) -> None:
        """Remove the Keychain entry. A key from the environment can't be removed from
        here: it stays until you delete it from .env (status() then still shows it)."""
        try:
            if self._keyring().get_password(SERVICE, provider) is not None:
                self._keyring().delete_password(SERVICE, provider)
        except Exception as exc:
            log.debug("Keychain unavailable for deleting (%s)", type(exc).__name__)
        self.store.update(lambda s: s.keys.pop(provider, None))

    def status(self, provider: KeyProvider) -> KeyStatus:
        key, source = self.get(provider), self.source(provider)
        meta = self.store.load().keys.get(provider) if source == "keychain" else None
        return KeyStatus(
            provider=provider,
            is_set=key is not None,
            masked=mask(key) if key else None,
            source=source,
            added_at=meta.added_at if meta else None,
            last_check_ok=meta.last_check_ok if meta else None,
        )

    @staticmethod
    def _no_keychain(provider: str) -> str:
        return (
            "There's no Keychain on this machine (a server or container), so the key can't "
            f"be saved here. Set {ENV_NAME[provider]} as an environment variable instead."
        )


# --- checking a key with a free call ---------------------------------------------------


def looks_wrong(provider: KeyProvider, key: str) -> str | None:
    """Catch the common paste mistakes before any network call."""
    if not key or len(key) > 300 or any(c.isspace() for c in key):
        return "That doesn't look like an API key (empty, too long, or has spaces)."
    if provider == "anthropic_admin" and not key.startswith("sk-ant-admin"):
        return "An admin key starts with sk-ant-admin. Create one in the Claude Console."
    if provider == "anthropic" and not key.startswith("sk-ant-"):
        return "An Anthropic API key starts with sk-ant-."
    if provider == "anthropic" and key.startswith("sk-ant-admin"):
        return "That is an admin key: add it as the Anthropic admin key instead."
    return None


def check_key(provider: KeyProvider, key: str, http) -> str | None:
    """None if the key works, else a calm reason. Every check is free: no tokens are used.

    http: an httpx2.Client (tests pass one with a MockTransport, so no real call happens).
    The reason never contains the key: it is built from status codes, not echoed text.
    """
    wrong = looks_wrong(provider, key)
    if wrong:
        return wrong
    try:
        if provider == "anthropic":
            # Listing models is free. The SDK is used, like every other Claude call.
            import anthropic

            client = anthropic.Anthropic(
                api_key=key, http_client=http, max_retries=0, timeout=TIMEOUT
            )
            try:
                client.models.list(limit=1)
            except anthropic.AuthenticationError:
                return "Anthropic didn't accept that key (401)."
            except anthropic.PermissionDeniedError:
                return "That key isn't allowed to list models (403)."
            except anthropic.APIConnectionError:
                return "Couldn't reach Anthropic to check the key. Try again."
            except anthropic.APIStatusError as exc:
                return f"Anthropic answered {exc.status_code} while checking the key."
            return None
        if provider == "anthropic_admin":
            # A one-day cost report: free, and only an admin key may read it. (The legacy
            # report is not in the SDK, so this is plain HTTP.)
            today = date.today()
            response = http.get(
                f"{ANTHROPIC_API}/v1/organizations/cost_report",
                params={
                    "starting_at": f"{today - timedelta(days=1)}T00:00:00Z",
                    "ending_at": f"{today}T00:00:00Z",
                    "bucket_width": "1d",
                },
                headers={"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
                timeout=TIMEOUT,
            )
            return _status_reason("Anthropic", response.status_code)
        if provider == "gemini":
            response = http.get(
                f"{GEMINI_API}/models",
                params={"pageSize": 1},
                headers={"x-goog-api-key": key},
                timeout=TIMEOUT,
            )
            return _status_reason("Google", response.status_code)
    except Exception as exc:  # a timeout, DNS failure...: say what kind, not the text
        return f"Couldn't check the key ({type(exc).__name__}). Try again."
    return "Unknown provider."


def _status_reason(who: str, status: int) -> str | None:
    if status == 200:
        return None
    if status in (400, 401, 403):
        return f"{who} didn't accept that key ({status})."
    return f"{who} answered {status} while checking the key. Try again later."


def http_client():
    """The HTTP client for key checks and provider reports (not for model calls)."""
    import httpx2

    return httpx2.Client(timeout=TIMEOUT)
