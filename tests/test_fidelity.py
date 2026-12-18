import csv
import json
import shutil

import pytest

from engine import fidelity
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.llm import FakeProvider, Usage

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")
RUBRIC = fidelity.load_rubric(BRAND)
JUDGED = ["brand_fidelity", "brand_accuracy", "luxury_positioning", "usability", "human_editing"]


def judge_reply(scores):
    """A fake judge that gives these scores (a list per call, used in turn)."""
    queue = list(scores)

    def reply(system, messages):
        s = queue.pop(0) if queue else 4
        return json.dumps({"scores": [{"id": c, "score": s, "reason": "r"} for c in JUDGED]})

    return FakeProvider(reply=reply)


def runner(text="A slow-poured candle for quiet evenings."):
    return lambda task: (text, [Usage("fake", "m", 1, 1)])


def evaluate(task, scores, text="A slow-poured candle for quiet evenings.", runs=3):
    judge = fidelity.FidelityJudge(BRAND, judge_reply(scores), RUBRIC)
    return fidelity.evaluate_task(task, runner(text), judge, RUBRIC, runs)


def task(**kw):
    return fidelity.FidelityTask(**{"id": "T1", "agent": "content", "goal": "a caption", **kw})


def test_rubric_has_the_six_criteria_with_five_levels_each():
    ids = [c.id for c in RUBRIC.criteria]
    assert ids == [
        "brand_fidelity",
        "brand_accuracy",
        "luxury_positioning",
        "usability",
        "consistency",
        "human_editing",
    ]
    assert all(sorted(c.levels) == [1, 2, 3, 4, 5] for c in RUBRIC.criteria)
    assert {c.method for c in RUBRIC.criteria} == {"judge", "runs", "edit_distance"}


def test_eval_set_has_three_tasks_per_agent():
    tasks = fidelity.load_tasks(BRAND)
    per_agent = {a: sum(t.agent == a for t in tasks) for a in {t.agent for t in tasks}}
    assert set(per_agent) == {"agent_zero", "content", "research", "competitor", "seo", "crm"}
    assert all(3 <= n <= 4 for n in per_agent.values())


def test_judge_prompt_has_the_rubric_but_not_the_measured_criterion():
    j = fidelity.FidelityJudge(BRAND, judge_reply([]), RUBRIC)
    assert "brand_accuracy (Brand accuracy)" in j.system and "slow-poured candles" in j.system
    assert "consistency (Consistency)" not in j.system  # measured from runs, not judged


@pytest.mark.parametrize(
    ("value", "expected"), [(0, 5), (0.25, 5), (0.3, 4), (1.0, 3), (1.2, 2), (9, 1)]
)
def test_level_mapping(value, expected):
    assert fidelity.level(value, [0.25, 0.5, 1.0, 1.5]) == expected


def test_stable_runs_are_consistent_and_varying_runs_are_not():
    assert evaluate(task(), [4, 4, 4]).scores["consistency"] == 5
    swinging = evaluate(task(), [5, 3, 1])
    assert swinging.scores["consistency"] == 1 and "spread 4.00" in swinging.sources["consistency"]
    assert swinging.scores["brand_fidelity"] == 3.0  # the mean of the three runs


def test_human_editing_is_measured_against_the_approved_version():
    same = evaluate(task(approved="A slow-poured candle for quiet evenings."), [2, 2, 2])
    assert same.scores["human_editing"] == 5 and same.sources["human_editing"].startswith(
        "measured"
    )
    rewritten = evaluate(task(approved="Completely different words here entirely."), [5, 5, 5])
    assert rewritten.scores["human_editing"] == 1  # the judge's 5 is ignored: measured wins


def test_human_editing_is_estimated_without_an_approved_version():
    r = evaluate(task(), [3, 3, 3])
    assert r.scores["human_editing"] == 3 and "estimated" in r.sources["human_editing"]


def test_edit_share():
    assert fidelity.edit_share("a b c d", "a b c d") == 0
    assert fidelity.edit_share("a b c d", "a b c x") == 0.25
    assert fidelity.edit_share("a b", "c d") == 1


def test_a_skipped_criterion_scores_one():
    def reply(system, messages):  # the judge forgets brand_accuracy
        return json.dumps({"scores": [{"id": "brand_fidelity", "score": 5, "reason": "r"}]})

    j = fidelity.FidelityJudge(BRAND, FakeProvider(reply=reply), RUBRIC)
    r = fidelity.evaluate_task(task(), runner(), j, RUBRIC, 1)
    assert r.scores["brand_accuracy"] == 1 and r.scores["brand_fidelity"] == 5


def test_table_and_owner_sheet_round_trip(tmp_path):
    results = [
        evaluate(task(id="A", agent="content"), [4, 4, 4]),
        evaluate(task(id="B", agent="seo"), [2, 3, 2]),
    ]
    table = fidelity.agent_table(results, RUBRIC)
    assert table["content"]["brand_fidelity"] == 4 and set(table) == {"content", "seo"}
    md = fidelity.markdown_table(table, RUBRIC)
    assert md.startswith("| Agent | Brand fidelity") and "| content | 4.0" in md

    sheet = fidelity.write_sheet(results, RUBRIC, tmp_path / "sheet.csv")
    rows = list(csv.DictReader(sheet.open()))
    assert len(rows) == 6 and rows[0]["judge_brand_fidelity"] == "4"
    assert rows[0]["owner_brand_fidelity"] == "" and "owner_approved_version" in rows[0]

    # the owner fills in two rows by hand
    rows[0]["owner_brand_fidelity"], rows[3]["owner_brand_fidelity"] = "2", "3"
    with sheet.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    gaps = fidelity.compare_sheet(sheet)
    assert gaps["brand_fidelity"] == {"rows": 2, "mean_gap": 1.5, "within_one": 0.5}
    assert "brand_accuracy" not in gaps  # nothing scored by the owner there


def test_runner_reaches_every_agent(tmp_path):
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    brand = load_brand(tmp_path / "b")
    fake = FakeProvider(reply=lambda s, m: "An answer.")
    run = fidelity.make_runner(brand, fake)
    text, usages = run(fidelity.FidelityTask(id="x", agent="agent_zero", goal="What do we make?"))
    assert text == "An answer." and len(usages) == 1
    # research with the fake's default search finds nothing: an honest, cheap answer
    text, _ = run(fidelity.FidelityTask(id="y", agent="research", goal="someone"))
    assert "No reliable public information" in text
    # competitor reports are not saved during evals
    run(fidelity.FidelityTask(id="z", agent="competitor", goal="a rival"))
    assert not (brand.path / "reports").exists()


# --- S4-05: verdicts, cost per task, ablation ---
def test_verdicts_follow_the_rubric_thresholds():
    ready = dict.fromkeys([c.id for c in RUBRIC.criteria], 4.5)
    assert fidelity.verdict(ready, RUBRIC) == "ready to use"
    inaccurate = {**ready, "brand_accuracy": 3.0}  # a high mean can't hide weak accuracy
    assert fidelity.verdict(inaccurate, RUBRIC) == "needs light editing"
    weak = dict.fromkeys(ready, 2.5)
    assert fidelity.verdict(weak, RUBRIC) == "needs human editing"


def test_final_table_has_cost_per_task_and_verdict():
    results = [evaluate(task(id="A"), [5, 5, 5]), evaluate(task(id="B"), [5, 5, 5])]
    table = fidelity.agent_table(results, RUBRIC)
    costs = fidelity.cost_per_task(results)
    md = fidelity.markdown_table(table, RUBRIC, costs)
    assert "Cost/task | Verdict |" in md and "| $0.0000 | ready to use |" in md


def test_memory_can_be_switched_off_for_an_ablation(tmp_path):
    from engine.agents.agent_zero import build_system_prompt
    from engine.agents.content import ContentAgent
    from engine.lessons import MEMORY_OFF, Lesson, store_for

    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    brand = load_brand(tmp_path / "b")
    store_for(brand.path).save(
        Lesson(
            id="L001",
            agent="all",
            lesson="Be concrete.",
            approved_example="Wax, light.",
            original="o",
            correction="c",
            created="d",
        )
    )
    (brand.path / "examples").mkdir()
    (brand.path / "examples" / "approved.md").write_text("An approved line.\n\nAnother one.")
    assert fidelity.memory_size(brand) == {
        "lessons": 1,
        "approved_examples": 2,
        "approved_rewrites": 1,  # an "all" lesson applies to content too
    }

    on = ContentAgent(brand, FakeProvider(reply=lambda s, m: "")).system
    off_brand = brand.model_copy(update={"memory_enabled": False})
    off = ContentAgent(off_brand, FakeProvider(reply=lambda s, m: "")).system
    assert "Be concrete." in on and "An approved line." in on
    assert "Be concrete." not in off and "An approved line." not in off and MEMORY_OFF in off
    assert "Be concrete." not in build_system_prompt(off_brand)
    assert "slow-poured candles" in off  # knowledge and voice are untouched


def test_ablation_table_shows_the_difference():
    rid = [c.id for c in RUBRIC.criteria]
    md = fidelity.ablation_table(
        {"content": dict.fromkeys(rid, 4.0)}, {"content": dict.fromkeys(rid, 3.5)}, RUBRIC
    )
    assert "| content | +0.5 |" in md and md.rstrip().endswith("+0.5 |")
