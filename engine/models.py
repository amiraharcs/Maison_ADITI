"""Which provider and model each agent uses (the panel's Models card).

The owner may run, say, the content agent on a bigger Claude model and the brand check on
a cheap one. Choices are saved in data/settings.json; with none saved, an agent uses the
configured PROVIDER and its model from .env, exactly as before.

The options come from the one price table (engine/usage.PRICES) plus the configured Gemini
and Ollama models, so a price is never written twice. Prices are the table's estimates,
not a quote: check the provider's pricing page before relying on them.

Three rules keep a saved choice from doing something it shouldn't:
- PROVIDER=fake (offline) ignores saved choices: offline must never reach the network.
- DEMO_ONLY uses a saved choice only if it is free: a public link must not spend credit.
- A saved choice that is no longer an option (a model left the price table) is ignored.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel

from engine.config import Settings
from engine.panel_settings import ModelChoice, PanelStore
from engine.usage import PRICES

log = logging.getLogger(__name__)

PanelAgent = Literal["agent_zero", "content", "research", "competitor", "seo", "crm", "brand_check"]
AGENTS: tuple[str, ...] = (
    "agent_zero",
    "content",
    "research",
    "competitor",
    "seo",
    "crm",
    "brand_check",
)
# The Settings field that holds each provider's model name.
MODEL_FIELD = {"anthropic": "model", "gemini": "gemini_model", "ollama": "ollama_model"}
PAID = {"anthropic"}  # the engine prices only Claude calls; Gemini (free tier) and Ollama cost 0


class ModelOption(BaseModel):
    provider: str
    model: str
    input_per_mtok_usd: float
    output_per_mtok_usd: float
    free: bool


def is_free(provider: str) -> bool:
    return provider not in PAID


def default_choice(settings: Settings) -> ModelChoice:
    field = MODEL_FIELD.get(settings.provider)
    model = getattr(settings, field) if field else "fake-model"
    return ModelChoice(provider=settings.provider, model=model)


def options(settings: Settings) -> list[ModelOption]:
    found = [
        ModelOption(
            provider="anthropic",
            model=name,
            input_per_mtok_usd=price.input,
            output_per_mtok_usd=price.output,
            free=False,
        )
        for name, price in PRICES.items()
    ]
    for provider in ("gemini", "ollama"):
        found.append(
            ModelOption(
                provider=provider,
                model=getattr(settings, MODEL_FIELD[provider]),
                input_per_mtok_usd=0.0,
                output_per_mtok_usd=0.0,
                free=True,
            )
        )
    if settings.provider == "fake":
        found.append(
            ModelOption(
                provider="fake",
                model="fake-model",
                input_per_mtok_usd=0.0,
                output_per_mtok_usd=0.0,
                free=True,
            )
        )
    if settings.demo_only:
        found = [o for o in found if o.free]
    return found


def is_option(settings: Settings, choice: ModelChoice) -> bool:
    return any(o.provider == choice.provider and o.model == choice.model for o in options(settings))


def stored_choice(
    settings: Settings, agent: str, store: PanelStore | None = None
) -> ModelChoice | None:
    """What the owner saved for an agent, if it is still an option. Shown in the panel."""
    choice = (store or PanelStore.for_settings(settings)).load().models.get(agent)
    if choice is None:
        return None
    if not is_option(settings, choice):
        log.warning("Ignoring the saved model for %s: it is no longer an option.", agent)
        return None
    return choice


def saved_choice(
    settings: Settings, agent: str, store: PanelStore | None = None
) -> ModelChoice | None:
    """The saved choice, if it may be USED under the current settings (the rules above)."""
    if settings.provider == "fake":
        return None
    choice = stored_choice(settings, agent, store)
    if choice is not None and settings.demo_only and not is_free(choice.provider):
        return None
    return choice


def choice_for(settings: Settings, agent: str, store: PanelStore | None = None) -> ModelChoice:
    return saved_choice(settings, agent, store) or default_choice(settings)


class ModelPicker:
    """picker(agent) -> the provider that agent should use. Built once per request (or per
    CLI command), so a change in the panel applies to the next request without a restart.

    base: the configured provider (already guarded). make: builds a raw provider from
    settings (engine.llm.raw_provider; tests pass a fake). Every provider it makes is
    wrapped in the BudgetGuard, with the same daily cap as the base."""

    def __init__(
        self,
        settings: Settings,
        base,
        make: Callable[[Settings], object] | None = None,
        daily_cap=None,
        store: PanelStore | None = None,
    ):
        self.settings = settings
        self.base = base
        self.make = make
        self.daily_cap = daily_cap
        self.store = store or PanelStore.for_settings(settings)
        self._made: dict[tuple[str, str], object] = {}

    def choice(self, agent: str) -> ModelChoice:
        return choice_for(self.settings, agent, self.store)

    def __call__(self, agent: str):
        choice = saved_choice(self.settings, agent, self.store)
        if choice is None or choice == default_choice(self.settings):
            return self.base
        key = (choice.provider, choice.model)
        if key not in self._made:
            from engine.budget import guarded
            from engine.llm import raw_provider

            own = self.settings.model_copy(
                update={"provider": choice.provider, MODEL_FIELD[choice.provider]: choice.model}
            )
            self._made[key] = guarded(
                (self.make or raw_provider)(own), self.settings, self.daily_cap
            )
        return self._made[key]

    def providers_in_use(self) -> set[str]:
        """Every provider some agent would use: for the private-brand rule (routes.py)."""
        return {self.choice(a).provider for a in AGENTS} | {self.base.name}
