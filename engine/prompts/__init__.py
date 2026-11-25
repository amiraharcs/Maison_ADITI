"""Generic prompt templates. Brand-specific text is filled in from brands/<BRAND>/."""

from pathlib import Path

PROMPTS_DIR = Path(__file__).parent


def load_template(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text()
