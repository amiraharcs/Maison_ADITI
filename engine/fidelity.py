"""The brand-fidelity evaluation (S3-04): every agent, six criteria, 1-5 each.

The rubric lives in brands/<brand>/evals/fidelity-rubric.yaml, so the engine knows how to
measure but not what "good" means for a brand. Each criterion has one of three methods:

- judge:          an LLM judge scores it 1-5 against the rubric's level descriptions;
- runs:           consistency. Each task runs several times; the spread (max - min) of the
                  judged scores across runs is mapped to 1-5 by the rubric's thresholds;
- edit_distance:  human editing required. The share of words that change between the
                  agent's output and an owner-approved version (difflib), mapped to 1-5.
                  With no approved version yet, the judge estimates it, marked "estimated".

Outputs:
- a results table per agent (numbers only, safe for a public doc);
- a CSV score sheet with the outputs and empty columns for the owner to score by hand
  (saved inside the brand folder, because it contains brand text);
- `compare_sheet`: how far the judge's scores are from the owner's, once she has filled it in.
"""

from __future__ import annotations

import csv
import difflib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from statistics import mean
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from engine.brand import Brand
from engine.llm import LLMProvider, Usage
from engine.prompts import load_template

Method = Literal["judge", "runs", "edit_distance"]


# --- the rubric (brand data) ---
class Criterion(BaseModel):
    id: str
    name: str
    method: Method
    question: str = ""
    levels: dict[int, str]  # 1..5 -> description
    thresholds: list[float] = Field(default_factory=list)  # for runs / edit_distance: 5,4,3,2


class Verdict(BaseModel):
    """When an agent counts as ready. Scores are the agent's means (1-5)."""

    ready_mean: float = 4.0  # mean of all six criteria
    ready_minimums: dict[str, float] = Field(
        default_factory=lambda: {"brand_accuracy": 4.0, "human_editing": 4.0}
    )
    light_mean: float = 3.0  # below this, or an accuracy under 3: needs human editing
    light_minimums: dict[str, float] = Field(default_factory=lambda: {"brand_accuracy": 3.0})


class Rubric(BaseModel):
    criteria: list[Criterion]
    verdict: Verdict = Field(default_factory=Verdict)

    def by_method(self, *methods: str) -> list[Criterion]:
        return [c for c in self.criteria if c.method in methods]

    def judged(self) -> list[Criterion]:
        """What the judge scores: the judge criteria, plus editing as an estimate."""
        return self.by_method("judge", "edit_distance")

    def prompt_text(self) -> str:
        blocks = []
        for c in self.judged():
            levels = "\n".join(f"  {n}: {c.levels[n]}" for n in sorted(c.levels))
            blocks.append(f"{c.id} ({c.name}): {c.question}\n{levels}")
        return "\n\n".join(blocks)


def load_rubric(brand: Brand) -> Rubric:
    raw = brand.read_file("evals/fidelity-rubric.yaml")
    if not raw:
        raise FileNotFoundError(f"No evals/fidelity-rubric.yaml in {brand.path}")
    return Rubric(**yaml.safe_load(raw))


def level(value: float, thresholds: list[float]) -> int:
    """Map a 'lower is better' measure to 1-5: <= thresholds[0] is 5, ... above all is 1."""
    for score, limit in zip((5, 4, 3, 2), thresholds, strict=False):
        if value <= limit:
            return score
    return 1


def edit_share(draft: str, approved: str) -> float:
    """Share of words changed between the draft and the approved version (0 = none)."""
    matcher = difflib.SequenceMatcher(None, draft.split(), approved.split(), autojunk=False)
    return round(1 - matcher.ratio(), 3)


# --- the eval set (brand data) ---
class FidelityTask(BaseModel):
    id: str
    agent: Literal["agent_zero", "content", "research", "competitor", "seo", "crm"]
    goal: str
    platform: str | None = None
    record: str | None = None  # for crm: a file under the brand folder
    approved: str | None = None  # the owner-approved version, when one exists


def load_tasks(brand: Brand) -> list[FidelityTask]:
    raw = yaml.safe_load(brand.read_file("evals/fidelity-tasks.yaml", "tasks: []"))
    return [FidelityTask(**t) for t in raw.get("tasks", [])]


# --- the judge (structured output) ---
class Score(BaseModel):
    id: str = Field(description="The criterion id")
    score: Literal[1, 2, 3, 4, 5]
    reason: str = Field(description="One sentence")


class Judgement(BaseModel):
    scores: list[Score]


class FidelityJudge:
    def __init__(self, brand: Brand, provider: LLMProvider, rubric: Rubric):
        self.provider = provider
        self.rubric = rubric
        self.system = load_template("fidelity_judge").format(
            brand_name=brand.config.display_name,
            rubric=rubric.prompt_text(),
            knowledge=brand.knowledge_block(),
            voice=brand.read_file("voice.md", "(no voice rules yet)").strip(),
        )

    def score(self, task: FidelityTask, output: str) -> tuple[dict[str, Score], Usage]:
        user = (
            f"<agent>\n{task.agent}\n</agent>\n\n<task>\n{task.goal}\n</task>\n\n"
            f"<output>\n{output}\n</output>"
        )
        c = self.provider.complete_json(
            self.system, [{"role": "user", "content": user}], Judgement, max_tokens=2000
        )
        judged: Judgement = c.parsed  # type: ignore[assignment]
        return {s.id: s for s in judged.scores}, c.usage


# --- running the evaluation ---
Runner = Callable[[FidelityTask], tuple[str, list[Usage]]]  # task -> (output text, usages)


@dataclass
class TaskResult:
    task: FidelityTask
    outputs: list[str]
    runs: list[dict[str, int]]  # per run: criterion id -> judged score
    reasons: list[dict[str, str]]
    scores: dict[str, float] = field(default_factory=dict)  # final, per criterion
    sources: dict[str, str] = field(default_factory=dict)  # judged / measured / estimated
    usages: list[Usage] = field(default_factory=list)


def evaluate_task(
    task: FidelityTask, runner: Runner, judge: FidelityJudge, rubric: Rubric, runs: int
) -> TaskResult:
    result = TaskResult(task=task, outputs=[], runs=[], reasons=[])
    for _ in range(runs):
        text, usages = runner(task)
        scores, usage = judge.score(task, text)
        result.outputs.append(text)
        result.usages += [*usages, usage]
        # A criterion the judge skipped scores 1: never assume a good score.
        result.runs.append(
            {c.id: scores[c.id].score if c.id in scores else 1 for c in rubric.judged()}
        )
        result.reasons.append(
            {c.id: scores[c.id].reason if c.id in scores else "not scored" for c in rubric.judged()}
        )

    for c in rubric.by_method("judge"):
        result.scores[c.id] = round(mean(r[c.id] for r in result.runs), 2)
        result.sources[c.id] = "judged"

    for c in rubric.by_method("edit_distance"):
        if task.approved:
            share = mean(edit_share(o, task.approved) for o in result.outputs)
            result.scores[c.id] = level(share, c.thresholds)
            result.sources[c.id] = f"measured ({share:.0%} of words changed)"
        else:
            result.scores[c.id] = round(mean(r[c.id] for r in result.runs), 2)
            result.sources[c.id] = "estimated by the judge (no approved version yet)"

    judged_ids = [c.id for c in rubric.by_method("judge")]
    for c in rubric.by_method("runs"):
        per_run = [mean(r[i] for i in judged_ids) for r in result.runs] if judged_ids else [0]
        spread = max(per_run) - min(per_run)
        result.scores[c.id] = level(spread, c.thresholds) if runs > 1 else 0
        result.sources[c.id] = f"measured (spread {spread:.2f} over {runs} runs)"
    return result


def agent_table(results: list[TaskResult], rubric: Rubric) -> dict[str, dict[str, float]]:
    """Average score per agent and criterion."""
    table: dict[str, dict[str, float]] = {}
    for agent in dict.fromkeys(r.task.agent for r in results):
        rows = [r for r in results if r.task.agent == agent]
        table[agent] = {c.id: round(mean(r.scores[c.id] for r in rows), 2) for c in rubric.criteria}
    return table


def verdict(scores: dict[str, float], rubric: Rubric) -> str:
    v = rubric.verdict
    avg = mean(scores.values())

    def meets(minimums: dict[str, float]) -> bool:
        return all(scores.get(k, 0) >= m for k, m in minimums.items())

    if avg >= v.ready_mean and meets(v.ready_minimums):
        return "ready to use"
    if avg >= v.light_mean and meets(v.light_minimums):
        return "needs light editing"
    return "needs human editing"


def cost_per_task(results: list[TaskResult]) -> dict[str, float]:
    """Average US$ per task (all its runs, agent calls and judge calls) for each agent."""
    from engine.usage import cost_usd

    out = {}
    for agent in dict.fromkeys(r.task.agent for r in results):
        rows = [r for r in results if r.task.agent == agent]
        out[agent] = round(mean(sum(cost_usd(u) for u in r.usages) for r in rows), 5)
    return out


def markdown_table(
    table: dict[str, dict[str, float]],
    rubric: Rubric,
    costs: dict[str, float] | None = None,
) -> str:
    """The results table. With costs, adds cost per task and the verdict per agent."""
    extra = " Cost/task | Verdict |" if costs is not None else ""
    head = "| Agent | " + " | ".join(c.name for c in rubric.criteria) + " | Mean |" + extra
    rule = "|---|" + "---|" * (len(rubric.criteria) + 1 + (2 if costs is not None else 0))
    rows = []
    for agent, scores in table.items():
        values = [scores[c.id] for c in rubric.criteria]
        row = f"| {agent} | " + " | ".join(f"{v:.1f}" for v in values) + f" | {mean(values):.1f} |"
        if costs is not None:
            row += f" ${costs.get(agent, 0):.4f} | {verdict(scores, rubric)} |"
        rows.append(row)
    return "\n".join([head, rule, *rows])


def ablation_table(
    with_memory: dict[str, dict[str, float]],
    without: dict[str, dict[str, float]],
    rubric: Rubric,
) -> str:
    """Score with the memory layers minus score without them, per agent and criterion."""
    head = "| Agent | " + " | ".join(c.name for c in rubric.criteria) + " | Mean |"
    rule = "|---|" + "---|" * (len(rubric.criteria) + 1)
    rows = []
    for agent in with_memory:
        if agent not in without:
            continue
        deltas = [with_memory[agent][c.id] - without[agent][c.id] for c in rubric.criteria]
        cells = " | ".join(f"{d:+.1f}" for d in deltas)
        rows.append(f"| {agent} | {cells} | {mean(deltas):+.1f} |")
    return "\n".join([head, rule, *rows])


def memory_size(brand: Brand) -> dict[str, int]:
    """How much the memory layers hold: an ablation with nothing in them measures nothing."""
    from engine.lessons import store_for

    store = store_for(brand.path)
    examples = brand.read_prompt("examples/approved.md")
    return {
        "lessons": len(store.all()),
        "approved_examples": len([p for p in examples.split("\n\n") if p.strip()]),
        "approved_rewrites": len(store.approved_examples("content")),
    }


# --- the owner's score sheet ---
def write_sheet(results: list[TaskResult], rubric: Rubric, path: Path) -> Path:
    """One row per output: the judge's scores, then empty owner_* columns to fill in."""
    path.parent.mkdir(parents=True, exist_ok=True)
    judged = rubric.judged()
    columns = ["task_id", "agent", "run", "task", "output"]
    columns += [f"judge_{c.id}" for c in judged]
    columns += [f"owner_{c.id}" for c in judged] + ["owner_approved_version", "owner_notes"]
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for r in results:
            for i, (text, scores) in enumerate(zip(r.outputs, r.runs, strict=True), start=1):
                row = {
                    "task_id": r.task.id,
                    "agent": r.task.agent,
                    "run": i,
                    "task": r.task.goal,
                    "output": text,
                }
                row.update({f"judge_{k}": v for k, v in scores.items()})
                writer.writerow(row)
    return path


def compare_sheet(path: Path) -> dict[str, dict[str, float]]:
    """Judge vs owner, per criterion: how many rows she scored, the mean absolute gap,
    and the share of rows where the two agree within one point."""
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    criteria = [
        c[len("judge_") :] for c in (rows[0].keys() if rows else []) if c.startswith("judge_")
    ]
    out = {}
    for c in criteria:
        pairs = [
            (float(r[f"judge_{c}"]), float(r[f"owner_{c}"]))
            for r in rows
            if r.get(f"owner_{c}", "").strip() and r.get(f"judge_{c}", "").strip()
        ]
        if pairs:
            gaps = [abs(j - o) for j, o in pairs]
            out[c] = {
                "rows": len(pairs),
                "mean_gap": round(mean(gaps), 2),
                "within_one": round(sum(g <= 1 for g in gaps) / len(gaps), 2),
            }
    return out


def save_json(results: list[TaskResult], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = [
        {
            "task": r.task.model_dump(),
            "scores": r.scores,
            "sources": r.sources,
            "runs": r.runs,
            "reasons": r.reasons,
            "outputs": r.outputs,
        }
        for r in results
    ]
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    return path


def make_runner(brand: Brand, provider: LLMProvider) -> Runner:
    """Runs the real agents. Imported here so this module stays importable on its own."""
    from engine.agents.agent_zero import AgentZero
    from engine.agents.competitor import CompetitorAgent
    from engine.agents.crm import load_record
    from engine.agents.specialists import get_agents
    from engine.contracts import Task

    agents = get_agents(brand, provider)
    agents["competitor"] = CompetitorAgent(brand, provider, save_reports=False)  # no clutter
    zero = AgentZero(brand, provider)

    def run(task: FidelityTask) -> tuple[str, list[Usage]]:
        if task.agent == "agent_zero":
            c = zero.ask(task.goal, remember=False)
            return c.text, [c.usage]
        context: dict = {}
        if task.platform:
            context["platform"] = task.platform
        if task.record:
            context["client_record"] = load_record(brand.path / task.record)
        result = agents[task.agent].run(
            Task(task_id=task.id, agent=task.agent, goal=task.goal, context=context)
        )
        return result.output.get("text", ""), result.usages

    return run
