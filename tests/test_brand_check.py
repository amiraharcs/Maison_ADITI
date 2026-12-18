import json

from engine.agents.brand_check import BrandChecker
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.llm import FakeProvider

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")


def judge(passed: bool, facts=None):
    out = {
        "verdicts": [
            {"id": v, "passed": passed, "reason": "tone check"} for v in ("V20", "V21", "V22")
        ],
        "fact_issues": facts or [],
        "suggested_rewrite": "A quiet candle.",
    }
    return FakeProvider(reply=lambda s, m: json.dumps(out))


def test_patterns_only_catch_hype():
    result = BrandChecker(BRAND).check("Our most iconic candle ever!", use_llm=False)
    failed = {r.id for r in result.rules if not r.passed}
    assert failed == {"V01", "V02"}
    assert not result.passed and result.block_failures == 1


def test_good_text_passes_with_judge():
    result = BrandChecker(BRAND, judge(True)).check("A slow-poured candle for a quiet evening.")
    assert result.passed and result.score == 100 and result.suggested_rewrite is None


def test_unsupported_fact_blocks():
    result = BrandChecker(BRAND, judge(True, ["'since 1890' is not in the knowledge"])).check(
        "Poured by hand since 1890."
    )
    assert not result.passed and result.fact_issues


def test_missing_judge_verdict_counts_as_fail():
    fake = FakeProvider(
        reply=lambda s, m: json.dumps({"verdicts": [], "fact_issues": [], "suggested_rewrite": "x"})
    )
    result = BrandChecker(BRAND, fake).check("A candle.")
    v20 = next(r for r in result.rules if r.id == "V20")
    assert not v20.passed and "did not answer" in v20.reason


def test_result_is_valid_json():
    result = BrandChecker(BRAND, judge(False)).check("Candle!")
    data = json.loads(result.model_dump_json())
    assert set(data) >= {"score", "passed", "rules", "fact_issues", "suggested_rewrite"}
