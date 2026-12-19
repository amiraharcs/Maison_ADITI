"""Settings the owner changes in the control panel, kept in data/settings.json.

.env holds what you set before starting the server; this file holds what you change while
it runs (the monthly limit, the model for each agent, when a key was added). It never
holds a key: keys live in the Keychain (engine/secrets.py).

data/ is git-ignored. A missing or broken file means "nothing saved yet", never a crash:
every reader falls back to the defaults in .env / engine/config.py.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from engine.config import Settings

log = logging.getLogger(__name__)
FILE = "settings.json"


class Budget(BaseModel):
    """The monthly spending limit. In US$, because the usage log and both providers'
    price lists are in US$: converting would add an exchange rate that drifts."""

    monthly_limit_usd: float = Field(gt=0, le=100_000)
    warn_at_percent: int = Field(80, ge=1, le=100)
    hard_stop: bool = True


class ModelChoice(BaseModel):
    provider: str
    model: str


class KeyMeta(BaseModel):
    """When a key was added and whether its check passed. Not secret, so not in the
    Keychain; the key itself is never written here."""

    added_at: str
    last_check_ok: bool


class PanelSettings(BaseModel):
    budget: Budget | None = None
    models: dict[str, ModelChoice] = Field(default_factory=dict)
    keys: dict[str, KeyMeta] = Field(default_factory=dict)


class PanelStore:
    """Read and write data/settings.json. One lock per file path, so two requests saving
    at the same moment don't overwrite each other's change."""

    _locks: dict[Path, threading.Lock] = {}

    def __init__(self, data_dir: Path):
        self.path = data_dir / FILE
        self.lock = self._locks.setdefault(self.path, threading.Lock())

    @classmethod
    def for_settings(cls, settings: Settings) -> PanelStore:
        return cls(settings.data_dir)

    def load(self) -> PanelSettings:
        try:
            return PanelSettings.model_validate_json(self.path.read_text())
        except FileNotFoundError:
            return PanelSettings()
        except (ValidationError, ValueError, OSError) as exc:
            log.warning(
                "Ignoring unreadable %s (%s); using defaults.", self.path, type(exc).__name__
            )
            return PanelSettings()

    def update(self, change) -> PanelSettings:
        """change(settings) edits a loaded copy in place; the result is saved atomically
        (write a temporary file, then rename), so a crash never leaves half a file."""
        with self.lock:
            current = self.load()
            change(current)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(current.model_dump(mode="json"), indent=2) + "\n")
            os.replace(tmp, self.path)
            return current


def budget(settings: Settings, store: PanelStore | None = None) -> Budget:
    """The saved limit, or MONTHLY_BUDGET_USD from config when none is saved."""
    saved = (store or PanelStore.for_settings(settings)).load().budget
    return saved or Budget(monthly_limit_usd=settings.monthly_budget_usd)
