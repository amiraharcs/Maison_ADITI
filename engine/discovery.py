"""The discovery boundary: how visible a brand wants to be in search, as data.

PROVISIONAL (S3-03): the real boundary waits for the owner. Each brand keeps its own in
brands/<brand>/discovery.yaml; without one, a conservative default applies.

Three parts, from fuzzy to exact:
- style:          guidance for the model (put in its prompt)
- allowed_topics / off_limits: topic areas; off-limits ones are refused before any cost
- banned_terms:   words that must never appear in a title or meta description (checked by code)
"""

from __future__ import annotations

import re

import yaml
from pydantic import BaseModel, Field

from engine.brand import Brand

DEFAULT_STYLE = [
    "Editorial depth over volume: one considered article beats many thin ones.",
    "Inform and invite; never sell in a title or meta description.",
    "No price, discount or ranking language, and no superlatives.",
    "No health, wellness or spiritual claims.",
]
DEFAULT_BANNED = [
    "best", "cheap", "cheapest", "discount", "deal", "deals", "sale", "price", "prices",
    "coupon", "promo", "top 10", "affordable", "dupe",
]  # fmt: skip


class DiscoveryBoundary(BaseModel):
    allowed_topics: list[str] = Field(default_factory=list)
    off_limits: list[str] = Field(default_factory=list)
    style: list[str] = Field(default_factory=lambda: list(DEFAULT_STYLE))
    banned_terms: list[str] = Field(default_factory=lambda: list(DEFAULT_BANNED))
    is_default: bool = False

    def off_limits_match(self, topic: str) -> str | None:
        """The off-limits area this topic falls into (by words), if any."""
        text = topic.lower()
        for area in self.off_limits:
            if _contains(text, area.lower()):
                return area
        return None

    def banned_in(self, text: str) -> list[str]:
        lowered = text.lower()
        return [t for t in self.banned_terms if _contains(lowered, t.lower())]

    def prompt_text(self) -> str:
        lines = ["Style:", *(f"- {s}" for s in self.style)]
        if self.allowed_topics:
            lines += ["Topics the brand welcomes:", *(f"- {t}" for t in self.allowed_topics)]
        if self.off_limits:
            lines += [
                "Off limits (never within the boundary):",
                *(f"- {t}" for t in self.off_limits),
            ]
        lines += [
            "Never use these words in titles or descriptions: " + ", ".join(self.banned_terms)
        ]
        if self.is_default:
            lines.append("(This is a conservative default: the brand has not set its own yet.)")
        return "\n".join(lines)


def _contains(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None


def load_boundary(brand: Brand) -> DiscoveryBoundary:
    raw = brand.read_file("discovery.yaml")
    if not raw.strip():
        return DiscoveryBoundary(is_default=True)
    return DiscoveryBoundary(**(yaml.safe_load(raw) or {}))
