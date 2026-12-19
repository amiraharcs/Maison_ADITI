"""Settings, read from environment variables and an optional .env file."""

from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    # No default on purpose: the engine must not assume any brand. Set BRAND in .env.
    brand: str = Field(description="Folder name under brands/")
    brands_dir: Path = REPO_ROOT / "brands"
    # SecretStr hides the value if settings are ever printed or logged.
    # Keys: the Keychain comes first (engine/secrets.py); these are the fallback.
    anthropic_api_key: SecretStr | None = None
    # An Anthropic ADMIN key (sk-ant-admin01-...) can read the organization's cost report.
    anthropic_admin_key: SecretStr | None = None
    # GEMINI_API_KEY is accepted too (the name Google and Render's blueprint use).
    google_api_key: SecretStr | None = Field(
        None, validation_alias=AliasChoices("google_api_key", "gemini_api_key")
    )
    # fake: offline placeholders, no network or cost (clicking through the panel, demos)
    # PROVIDER, or LLM_PROVIDER (the name in render.yaml).
    provider: Literal["anthropic", "gemini", "ollama", "fake"] = Field(
        "anthropic", validation_alias=AliasChoices("provider", "llm_provider")
    )
    # An alias that follows Google's newest Flash; pin a version for repeatable evals.
    gemini_model: str = "gemini-flash-latest"
    model: str = "claude-haiku-5-5"
    router_model: str | None = None  # e.g. claude-haiku-5-5 when MODEL is bigger
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:8b"
    ollama_num_ctx: int = 16384  # context window; more needs more memory
    ollama_think: bool = False  # let thinking models reason first (better, much slower)
    usage_log: Path = REPO_ROOT / "logs" / "usage.jsonl"
    # Panel settings the owner changes in the browser (data/settings.json, git-ignored).
    data_dir: Path = REPO_ROOT / "data"
    runs_dir: Path = REPO_ROOT / "logs" / "runs"  # one trace per Agent Zero request
    # The monthly budget range from the S1-01 research, for `engine costs`.
    budget_low_usd: float = 20.0
    budget_high_usd: float = 40.0
    # Password for the owner's web page (`engine web`). The page will not start without it.
    web_password: SecretStr | None = None
    # The control panel's monthly budget line (US$), shown on the Overview screen.
    monthly_budget_usd: float = 40.0
    # Fictional brands that are safe to show anyone and to run on free model tiers.
    # (The example brand is public by design: it ships with the repo.)
    demo_brands: list[str] = ["example-brand"]
    # Free model tiers. Their terms may let the provider keep or learn from prompts, so the
    # panel API refuses to send private (non-demo) brand data to them.
    free_providers: list[str] = ["gemini"]
    # DEMO_ONLY=true: a public demo (scripts/demo-tunnel.sh). Only DEMO_BRANDS are served,
    # knowledge is read-only, and the app refuses to start on the paid provider.
    demo_only: bool = False
    # A paid demo (DEMO_ONLY on PROVIDER=anthropic) needs an access code: every request that
    # calls the model must send it. Without one the app refuses to start on the paid provider.
    demo_access_code: SecretStr | None = None
    # Caps on model-calling requests in DEMO_ONLY mode, so a shared link can't run up a bill.
    demo_max_requests_per_day: int = 100  # all visitors together, reset at midnight UTC
    demo_max_requests_per_visitor_hour: int = 15  # per visitor IP, rolling hour
    demo_max_requests_per_visitor_minute: int = 5  # per visitor IP, rolling minute
    demo_max_requests_per_visitor_day: int = 30  # per visitor IP, reset at midnight UTC
    # Model CALLS per day across all visitors (one request can make several calls). Counted
    # in the BudgetGuard (engine/budget.py), where every call passes. DEMO_ONLY only.
    daily_call_cap: int = 150
    demo_max_message_chars: int = 2000  # any text a visitor sends
    demo_max_tokens: int = 2000  # the longest answer a demo call may ask the model for
    # CORS: the one other website allowed to call this API from a browser (e.g. a portfolio
    # page). Unset: same-origin only, which is all the panel itself needs.
    allowed_origin: str | None = None

    @property
    def usage_dir(self) -> Path:
        return self.usage_log.parent

    @property
    def brand_dir(self) -> Path:
        return self.brands_dir / self.brand


def get_settings() -> Settings:
    return Settings()
