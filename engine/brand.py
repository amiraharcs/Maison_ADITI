"""Load a brand folder: its config (brand.yaml) and its knowledge files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel


class BrandConfig(BaseModel):
    """The contents of brands/<name>/brand.yaml."""

    id: str
    display_name: str
    language: str = "en-GB"
    description: str = ""


class Brand(BaseModel):
    config: BrandConfig
    path: Path
    knowledge: dict[str, dict[str, Any]]  # area name -> parsed YAML file
    knowledge_text: dict[str, str]  # area name -> raw file text (what the model reads)

    def knowledge_block(self) -> str:
        """All knowledge files as one block, each wrapped in a tag. Order is fixed so the
        prompt is byte-identical on every call (needed for prompt caching)."""
        return "\n\n".join(
            f'<area name="{area}">\n{text.strip()}\n</area>'
            for area, text in sorted(self.knowledge_text.items())
        )

    def read_file(self, relative: str, default: str = "") -> str:
        path = self.path / relative
        return path.read_text() if path.exists() else default

    @property
    def record_count(self) -> int:
        return sum(
            len(f.get("entries", [])) + len(f.get("usage_rules", [])) + len(f.get("archetypes", []))
            for f in self.knowledge.values()
        )


class BrandNotFoundError(FileNotFoundError):
    pass


def load_brand(brand_dir: Path) -> Brand:
    config_file = brand_dir / "brand.yaml"
    if not config_file.exists():
        available = sorted(
            p.name for p in brand_dir.parent.iterdir() if (p / "brand.yaml").exists()
        )
        raise BrandNotFoundError(
            f"No brand.yaml in {brand_dir}. Available brands: {', '.join(available) or 'none'}"
        )
    config = BrandConfig(**yaml.safe_load(config_file.read_text()))
    files = sorted((brand_dir / "knowledge").glob("*.yaml"))
    texts = {f.stem: f.read_text() for f in files}
    knowledge = {area: yaml.safe_load(text) for area, text in texts.items()}
    return Brand(config=config, path=brand_dir, knowledge=knowledge, knowledge_text=texts)
