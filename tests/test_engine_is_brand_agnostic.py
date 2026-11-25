"""Acceptance criterion from S1-05: engine code has no hard-coded brand names or text.

Every brand folder name (except the template) is treated as a forbidden word inside engine/.
"""

import re

from engine.config import REPO_ROOT


def brand_words() -> set[str]:
    words = set()
    for folder in (REPO_ROOT / "brands").iterdir():
        if folder.is_dir() and not folder.name.startswith("_"):
            words.add(folder.name.lower())
            words.update(w for w in re.split(r"[-_]", folder.name.lower()) if len(w) > 3)
    words -= {"brand", "example"}  # generic words, not brand names
    return words


def test_engine_mentions_no_brand():
    offenders = []
    for path in (REPO_ROOT / "engine").rglob("*.py"):
        text = path.read_text().lower()
        offenders += [f"{path.name}: {w}" for w in brand_words() if w in text]
    assert offenders == [], f"Brand-specific text found in engine/: {offenders}"
