"""Load a brand folder: its config (brand.yaml) and its knowledge files."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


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
    # The memory layers (lessons, approved examples). Off only for ablation runs, to measure
    # what they add (S4-05).
    memory_enabled: bool = True

    def knowledge_block(self, areas: Iterable[str] | None = None) -> str:
        """Knowledge files as one block, each wrapped in a tag. Order is fixed so the
        prompt is byte-identical on every call (needed for prompt caching).

        areas: only include these areas (a "slice" for one agent). None means all of them.
        Areas the brand doesn't have are skipped, so a small brand still works."""
        wanted = None if areas is None else set(areas)
        return "\n\n".join(
            f'<area name="{area}">\n{text.strip()}\n</area>'
            for area, text in sorted(self.knowledge_text.items())
            if wanted is None or area in wanted
        )

    def read_file(self, relative: str, default: str = "") -> str:
        path = self.path / relative
        return path.read_text() if path.exists() else default

    def read_prompt(self, relative: str, default: str = "") -> str:
        """A prompt file without its <!-- comments -->, which are notes for people (such as
        the guidance in the template files), not instructions for the model."""
        text = HTML_COMMENT.sub("", self.read_file(relative)).strip()
        return text or default

    def entry_ids(self, areas: Iterable[str] | None = None) -> set[str]:
        """Ids of the knowledge entries (e.g. positioning.one-line) in the given areas."""
        wanted = None if areas is None else set(areas)
        ids = set()
        for area, data in self.knowledge.items():
            if wanted is None or area in wanted:
                for key in ("entries", "usage_rules", "archetypes"):
                    ids.update(e["id"] for e in data.get(key, []) if "id" in e)
        return ids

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
