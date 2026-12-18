import shutil

import pytest

from engine.agents.content import ContentAgent
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.lessons import Lesson, store_for
from engine.llm import FakeProvider

APPROVED = "Wax, light, and the hour after rain."


@pytest.fixture
def brand(tmp_path):
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    return load_brand(tmp_path / "b")


def system(brand) -> str:
    return ContentAgent(brand, FakeProvider(reply=lambda s, m: "")).system


def test_no_examples_yet(brand):
    assert "(no approved examples yet)" in system(brand)


def test_approved_md_is_loaded_into_the_content_prompt(brand):
    (brand.path / "examples").mkdir()
    (brand.path / "examples" / "approved.md").write_text(f"<!-- owner approved -->\n{APPROVED}\n")
    prompt = system(brand)
    assert APPROVED in prompt and "owner approved" not in prompt  # comments are stripped
    assert prompt.index("<examples>") < prompt.index(APPROVED) < prompt.index("</examples>")


def test_template_file_alone_adds_nothing(brand):
    # The template's approved.md is only a comment, so copying it changes no prompt.
    (brand.path / "examples").mkdir()
    shutil.copy(
        REPO_ROOT / "brands" / "_template" / "examples" / "approved.md", brand.path / "examples"
    )
    assert "(no approved examples yet)" in system(brand)


def test_approved_rewrites_from_lessons_are_included(brand):
    store_for(brand.path).save(
        Lesson(
            id="L001",
            agent="content",
            lesson="Be concrete.",
            approved_example=APPROVED,
            original="o",
            correction="c",
            created="d",
        )
    )
    assert f"- {APPROVED}" in system(brand)
