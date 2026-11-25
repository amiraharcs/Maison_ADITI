"""Settings, read from environment variables and an optional .env file."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    # No default on purpose: the engine must not assume any brand. Set BRAND in .env.
    brand: str = Field(description="Folder name under brands/")
    brands_dir: Path = REPO_ROOT / "brands"
    # SecretStr hides the value if settings are ever printed or logged.
    anthropic_api_key: SecretStr | None = None
    provider: Literal["anthropic", "ollama"] = "anthropic"
    model: str = "claude-haiku-5-5"
    router_model: str | None = None  # e.g. claude-haiku-5-5 when MODEL is bigger
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:8b"
    usage_log: Path = REPO_ROOT / "logs" / "usage.jsonl"

    @property
    def brand_dir(self) -> Path:
        return self.brands_dir / self.brand


def get_settings() -> Settings:
    return Settings()
