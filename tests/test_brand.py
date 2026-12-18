from pathlib import Path

import pytest

from engine.brand import BrandNotFoundError, load_brand
from engine.config import REPO_ROOT
from engine.validate import validate_knowledge

BRANDS = REPO_ROOT / "brands"
SCHEMA = BRANDS / "_template" / "knowledge.schema.json"


def test_example_brand_loads():
    brand = load_brand(BRANDS / "example-brand")
    assert brand.config.id == "example-brand"
    assert brand.record_count == 15


def test_unknown_brand_gives_a_helpful_error():
    with pytest.raises(BrandNotFoundError, match="Available brands"):
        load_brand(BRANDS / "no-such-brand")


def test_example_brand_knowledge_is_valid():
    assert validate_knowledge(BRANDS / "example-brand" / "knowledge", SCHEMA) == []


def test_entry_without_sources_is_rejected(tmp_path: Path):
    (tmp_path / "positioning.yaml").write_text(
        "area: positioning\nbrand: x\nsource_document: d\nversion: 1\n"
        "entries:\n  - id: positioning.a\n    visibility: public\n    content: hi\n"
    )
    problems = validate_knowledge(tmp_path, SCHEMA)
    assert any("sources" in p for p in problems)
