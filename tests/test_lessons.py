import json
import shutil

import pytest

from engine.agents.agent_zero import build_system_prompt
from engine.agents.brand_check import BrandChecker
from engine.agents.content import ContentAgent
from engine.agents.research import ResearchAgent
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.contracts import Task
from engine.lessons import MAX_LESSONS_PER_AGENT, Lesson, LessonStore, learn, store_for
from engine.llm import FakeProvider

LESSON = "Open with one physical image before any idea."


@pytest.fixture
def brand(tmp_path):
    # A private copy of the example brand, so tests never write lessons into the repo.
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    return load_brand(tmp_path / "b")


def learner(lesson=LESSON, example=""):
    out = {"lesson": lesson, "applies_when": "captions", "approved_example": example}
    return FakeProvider(reply=lambda s, m: json.dumps(out))


def make(store: LessonStore, agent="content", text="x") -> Lesson:
    lesson = Lesson(
        id=store.next_id(), agent=agent, lesson=text, original="o", correction="c", created="d"
    )
    store.save(lesson)
    return lesson


def test_correction_becomes_one_readable_file(brand):
    store = store_for(brand.path)
    lesson, usage = learn(
        learner(), "Example Brand", "content", "A candle.", "Too abstract: show the flame.", store
    )
    assert lesson.id == "L001" and lesson.lesson == LESSON and usage.provider == "fake"
    files = list((brand.path / "lessons").glob("*.yaml"))
    assert [f.name for f in files] == ["L001.yaml"]
    assert LESSON in files[0].read_text()  # plain YAML the owner can read and edit
    assert store.all()[0].correction == "Too abstract: show the flame."


def test_the_learner_sees_the_original_and_the_correction(brand):
    fake = learner()
    learn(fake, "Example Brand", "content", "A candle.", "Show the flame.", store_for(brand.path))
    system, messages = fake.calls[0]
    assert "ONE lesson" in system and "General, not about this one text" in system
    assert "A candle." in messages[0]["content"] and "Show the flame." in messages[0]["content"]


def test_saved_lesson_changes_the_next_session(brand):
    """Session 1 saves a lesson. Session 2 is a brand-new agent: it reads the lesson from
    disk, and the (fake) model's output changes because the lesson is in its prompt."""

    def model(system, messages):
        text = "Wax pools under a low flame." if LESSON in system else "Our candle is calm."
        return json.dumps({"drafts": [{"text": text, "rationale": "r"}], "open_questions": []})

    def run_session():
        agent = ContentAgent(brand, FakeProvider(reply=model), BrandChecker(brand), False)
        return agent, agent.run(Task(task_id="t", agent="content", goal="a caption"))

    before_agent, before = run_session()
    assert LESSON not in before_agent.system and before.output["text"] == "Our candle is calm."

    learn(
        learner(),
        "Example Brand",
        "content",
        "Our candle is calm.",
        "Show it.",
        store_for(brand.path),
    )

    after_agent, after = run_session()
    assert f"[L001] {LESSON}" in after_agent.system
    assert after.output["text"] == "Wax pools under a low flame."


def test_each_agent_loads_only_its_own_lessons_and_shared_ones(brand):
    store = store_for(brand.path)
    make(store, "content", "content rule")
    make(store, "research", "research rule")
    make(store, "all", "shared rule")
    make(store, "agent_zero", "zero rule")

    content = ContentAgent(brand, FakeProvider(reply=lambda s, m: "")).system
    research = ResearchAgent(brand, FakeProvider(reply=lambda s, m: "")).system
    zero = build_system_prompt(brand)
    assert "content rule" in content and "shared rule" in content and "research rule" not in content
    assert "research rule" in research and "content rule" not in research
    assert "zero rule" in zero and "shared rule" in zero and "content rule" not in zero


def test_memory_stays_small(brand):
    store = store_for(brand.path)
    for i in range(MAX_LESSONS_PER_AGENT + 5):
        make(store, text=f"rule {i}")
    kept = store.for_agent("content")
    assert (
        len(kept) == MAX_LESSONS_PER_AGENT
        and kept[-1].lesson == f"rule {MAX_LESSONS_PER_AGENT + 4}"
    )


def test_list_and_delete(brand):
    store = store_for(brand.path)
    make(store)
    make(store)
    assert [x.id for x in store.all()] == ["L001", "L002"]
    assert store.delete("L001") and [x.id for x in store.all()] == ["L002"]
    assert not store.delete("L001")  # already gone
    assert not store.delete("../brand")  # only real lesson ids
    assert store.next_id() == "L003"  # ids are never reused while higher ones exist


def test_no_lessons_is_stable(brand):
    # No folder yet: prompts still build, and stay byte-identical (prompt caching).
    assert "(no lessons yet)" in build_system_prompt(brand)
    assert build_system_prompt(brand) == build_system_prompt(brand)


def test_approved_examples_are_kept(brand):
    store = store_for(brand.path)
    learn(
        learner(example="Wax, light, a low room."), "B", "content", "o", "Use: Wax, light...", store
    )
    assert store.approved_examples("content") == ["Wax, light, a low room."]
