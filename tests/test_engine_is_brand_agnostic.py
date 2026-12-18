"""Acceptance criterion from S1-05: engine code has no hard-coded brand names or text.

Every brand folder name (except the template) is treated as a forbidden word inside engine/.
In CI the private brand folder doesn't exist, so extra words can come from the
PRIVATE_BRAND_WORDS environment variable (comma-separated; a GitHub repository variable),
which keeps the private name out of the code.
"""

import os
import re

from engine.config import REPO_ROOT


def brand_words() -> set[str]:
    words = set()
    for folder in (REPO_ROOT / "brands").iterdir():
        if folder.is_dir() and not folder.name.startswith("_"):
            words.add(folder.name.lower())
            words.update(w for w in re.split(r"[-_]", folder.name.lower()) if len(w) > 3)
    words -= {"brand", "example"}  # generic words, not brand names
    # The fictional example brand is public by design: config names it as the default demo
    # brand (DEMO_BRANDS), so the panel and DEMO_ONLY mode know what is safe to show.
    words -= {"example-brand"}
    extra = os.environ.get("PRIVATE_BRAND_WORDS", "")
    words |= {w.strip().lower() for w in extra.split(",") if len(w.strip()) > 3}
    return words


def test_engine_mentions_no_brand():
    offenders = []
    for path in (REPO_ROOT / "engine").rglob("*.py"):
        text = path.read_text().lower()
        offenders += [f"{path.name}: {w}" for w in brand_words() if w in text]
    assert offenders == [], f"Brand-specific text found in engine/: {offenders}"


def test_extra_words_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("PRIVATE_BRAND_WORDS", "Secret-House, xy")
    words = brand_words()
    assert "secret-house" in words and "xy" not in words  # very short words are ignored
