"""Agent Zero's brand check: score a text for voice and factual accuracy.

Two stages, cheapest first:
1. Pattern rules: regexes run in Python. Free, instant, deterministic.
2. Judge rules: yes/no questions answered by an LLM with structured output (JSON
   that is guaranteed to match a schema). Skipped with use_llm=False.
"""

from __future__ import annotations

import re
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from engine.brand import Brand
from engine.llm import LLMProvider, Usage
from engine.prompts import load_template


class Rule(BaseModel):
    id: str
    name: str
    type: Literal["pattern", "judge"]
    severity: Literal["block", "warn"]
    pattern: str | None = None
    question: str | None = None
    source: str = ""


class Checklist(BaseModel):
    rules: list[Rule]
    max_warn_failures: int = 2
    test_examples: dict = Field(default_factory=dict)


# --- what the LLM must return (structured output schema) ---
class RuleVerdict(BaseModel):
    id: str = Field(description="The rule id, e.g. V20")
    passed: bool
    reason: str = Field(description="One plain-English sentence, quoting the words at fault")


class JudgeOutput(BaseModel):
    verdicts: list[RuleVerdict]
    fact_issues: list[str]
    suggested_rewrite: str


# --- what the brand check returns ---
class RuleResult(BaseModel):
    id: str
    name: str
    type: str
    severity: str
    passed: bool
    reason: str


class BrandCheckResult(BaseModel):
    text: str
    score: int = Field(description="Percentage of rules passed, 0-100")
    passed: bool
    block_failures: int
    warn_failures: int
    rules: list[RuleResult]
    fact_issues: list[str] = []
    suggested_rewrite: str | None = None
    llm_used: bool


def load_checklist(brand: Brand) -> Checklist:
    data = yaml.safe_load(brand.read_file("voice-checklist.yaml", "rules: []"))
    return Checklist(
        rules=data.get("rules", []),
        max_warn_failures=data.get("scoring", {}).get("max_warn_failures", 2),
        test_examples=data.get("test_examples", {}),
    )


def run_patterns(text: str, rules: list[Rule]) -> list[RuleResult]:
    results = []
    for rule in rules:
        match = re.search(rule.pattern or "", text)
        reason = f'found "{match.group(0)}"' if match else "ok"
        results.append(
            RuleResult(
                **rule.model_dump(include={"id", "name", "type", "severity"}),
                passed=match is None,
                reason=reason,
            )
        )
    return results


class BrandChecker:
    def __init__(self, brand: Brand, provider: LLMProvider | None = None):
        self.brand = brand
        self.provider = provider
        self.checklist = load_checklist(brand)
        self.patterns = [r for r in self.checklist.rules if r.type == "pattern"]
        self.judges = [r for r in self.checklist.rules if r.type == "judge"]
        rules_text = "\n".join(f"{r.id} ({r.severity}): {r.question}" for r in self.judges)
        self.system = load_template("brand_check").format(
            rules=rules_text,
            knowledge=brand.knowledge_block(),
            voice=brand.read_file("voice.md", "").strip(),
        )
        self.last_usage: Usage | None = None

    def check(self, text: str, use_llm: bool = True) -> BrandCheckResult:
        results = run_patterns(text, self.patterns)
        fact_issues: list[str] = []
        rewrite = None
        llm_used = use_llm and self.provider is not None and bool(self.judges)

        if llm_used:
            auto_fails = [f"{r.id} {r.name}: {r.reason}" for r in results if not r.passed]
            user = f"<text>\n{text}\n</text>\n\nAutomatic failures already found: " + (
                "; ".join(auto_fails) or "none"
            )
            completion = self.provider.complete_json(
                self.system, [{"role": "user", "content": user}], JudgeOutput, max_tokens=3000
            )
            self.last_usage = completion.usage
            judged: JudgeOutput = completion.parsed  # type: ignore[assignment]
            by_id = {v.id: v for v in judged.verdicts}
            for rule in self.judges:
                v = by_id.get(rule.id)
                results.append(
                    RuleResult(
                        **rule.model_dump(include={"id", "name", "type", "severity"}),
                        # A rule the judge skipped counts as failed: never assume a pass.
                        passed=v.passed if v else False,
                        reason=v.reason if v else "the judge did not answer this rule",
                    )
                )
            fact_issues = judged.fact_issues
            rewrite = judged.suggested_rewrite

        blocks = sum(1 for r in results if not r.passed and r.severity == "block")
        warns = sum(1 for r in results if not r.passed and r.severity == "warn")
        if fact_issues:
            blocks += 1  # an unsupported fact always blocks
        score = round(100 * sum(r.passed for r in results) / len(results)) if results else 100
        return BrandCheckResult(
            text=text,
            score=score,
            passed=blocks == 0 and warns <= self.checklist.max_warn_failures,
            block_failures=blocks,
            warn_failures=warns,
            rules=results,
            fact_issues=fact_issues,
            suggested_rewrite=rewrite if (blocks or warns) else None,
            llm_used=llm_used,
        )
