"""Command line entry point: `uv run engine <command>`.

hello                      show the active brand and settings
validate                   check the brand's knowledge files
ask "question"             ask Agent Zero one question
chat                       talk to Agent Zero (type 'exit' to stop)
eval-qa                    run Agent Zero's test questions
brand-check "text"         score a text for voice and facts
eval-brand-check           run the brand check on the good/bad examples
"""

from __future__ import annotations

import argparse
import sys

from pydantic import ValidationError

from engine import __version__
from engine.agents.agent_zero import AgentZero
from engine.agents.brand_check import BrandChecker, BrandCheckResult
from engine.agents.orchestrator import Orchestrator
from engine.agents.router import KeywordRouter, LLMRouter
from engine.brand import Brand, BrandNotFoundError, load_brand
from engine.config import Settings, get_settings
from engine.evals import run_qa, run_router_eval
from engine.llm import FakeProvider, LLMProvider, Usage, get_provider
from engine.usage import cost_usd, describe, log_usage
from engine.validate import validate_knowledge


def _brand(settings: Settings) -> Brand:
    try:
        return load_brand(settings.brand_dir)
    except BrandNotFoundError as exc:
        sys.exit(str(exc))


def _provider(settings: Settings) -> LLMProvider:
    try:
        return get_provider(settings)
    except (RuntimeError, ValueError) as exc:
        sys.exit(str(exc))


def _record(settings: Settings, usage: Usage | None, agent: str) -> None:
    if usage is None:
        return
    print(f"  {describe(usage)}")
    log_usage(usage, agent, settings.usage_log)


def cmd_hello(s: Settings, args) -> int:
    brand = _brand(s)
    key = "set" if s.anthropic_api_key else "not set"
    model = s.model if s.provider == "anthropic" else s.ollama_model
    print(f"Hello from the engine v{__version__}.")
    print(f"Active brand: {brand.config.display_name} ({brand.config.id})")
    print(f"Knowledge: {len(brand.knowledge)} files, {brand.record_count} records")
    print(f"Provider: {s.provider} ({model})  |  Anthropic key: {key}")
    return 0


def cmd_validate(s: Settings, args) -> int:
    schema = s.brands_dir / "_template" / "knowledge.schema.json"
    problems = validate_knowledge(s.brand_dir / "knowledge", schema)
    for p in problems:
        print(f"FAIL {p}")
    print("All knowledge files valid." if not problems else f"{len(problems)} problem(s).")
    return 1 if problems else 0


def cmd_ask(s: Settings, args) -> int:
    agent = AgentZero(_brand(s), _provider(s))
    completion = agent.ask(args.question)
    print(completion.text)
    _record(s, completion.usage, "agent_zero")
    return 0


def cmd_chat(s: Settings, args) -> int:
    brand = _brand(s)
    agent = AgentZero(brand, _provider(s))
    print(f"Agent Zero for {brand.config.display_name}. Type 'exit' to stop.\n")
    while True:
        try:
            question = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in {"exit", "quit"}:
            break
        if question:
            completion = agent.ask(question)
            print(f"\nagent zero> {completion.text}")
            _record(s, completion.usage, "agent_zero")
            print()
    return 0


def cmd_eval_qa(s: Settings, args) -> int:
    brand = _brand(s)
    agent = AgentZero(brand, _provider(s))
    results = run_qa(agent, brand.path / "evals" / "agent-zero-questions.yaml")
    for r in results:
        print(f"{'PASS' if r.passed else 'FAIL'} {r.id} {r.question}")
        if not r.passed or args.verbose:
            print(f"     answer: {r.answer.strip()[:400]}")
            print(f"     reason: {r.reason}")
        log_usage(r.usage, "agent_zero_eval", s.usage_log)
    passed = sum(r.passed for r in results)
    tokens = sum(r.usage.input_tokens + r.usage.output_tokens for r in results)
    cost = sum(cost_usd(r.usage) for r in results)
    print(f"\n{passed}/{len(results)} passed  |  {tokens} tokens  |  ${cost:.4f}")
    return 0 if passed >= args.min_pass else 1


def _print_check(result: BrandCheckResult) -> None:
    verdict = "PASS" if result.passed else "FAIL"
    print(
        f"{verdict}  score {result.score}/100  ({result.block_failures} block, "
        f"{result.warn_failures} warn failures)"
    )
    for r in result.rules:
        if not r.passed:
            print(f"  x {r.id} [{r.severity}] {r.name}: {r.reason}")
    for issue in result.fact_issues:
        print(f"  x fact: {issue}")
    if result.suggested_rewrite:
        print(f"  suggested rewrite: {result.suggested_rewrite}")
    if not result.llm_used:
        print("  (pattern rules only; judge rules were skipped)")


def cmd_brand_check(s: Settings, args) -> int:
    brand = _brand(s)
    checker = BrandChecker(brand, None if args.no_llm else _provider(s))
    result = checker.check(args.text, use_llm=not args.no_llm)
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        _print_check(result)
    _record(s, checker.last_usage, "brand_check")
    return 0 if result.passed else 1


def cmd_eval_brand_check(s: Settings, args) -> int:
    brand = _brand(s)
    checker = BrandChecker(brand, None if args.no_llm else _provider(s))
    examples = checker.checklist.test_examples
    cases = [(t, True) for t in examples.get("good", [])]
    cases += [(b["text"], False) for b in examples.get("bad", [])]
    correct, scores = 0, {True: [], False: []}
    for text, should_pass in cases:
        result = checker.check(text, use_llm=not args.no_llm)
        _record(s, checker.last_usage, "brand_check_eval")
        ok = result.passed == should_pass
        correct += ok
        scores[should_pass].append(result.score)
        label = "good" if should_pass else "bad "
        print(f"{'ok  ' if ok else 'MISS'} {label} score {result.score:>3}  {text}")
        if not ok or args.verbose:
            for r in result.rules:
                if not r.passed:
                    print(f"        x {r.id} {r.name}: {r.reason}")

    def avg(xs):
        return sum(xs) / len(xs) if xs else 0

    print(
        f"\n{correct}/{len(cases)} classified correctly  |  average score: "
        f"good {avg(scores[True]):.0f}, bad {avg(scores[False]):.0f}"
    )
    return 0 if correct == len(cases) else 1


def _router(s: Settings, brand: Brand, keywords: bool):
    if keywords:
        return KeywordRouter()
    provider = _provider(s)
    if s.router_model and s.provider == "anthropic":
        provider.model = s.router_model  # a cheaper model just for routing
    return LLMRouter(brand, provider)


def cmd_run(s: Settings, args) -> int:
    brand = _brand(s)
    try:
        provider = get_provider(s)
    except (RuntimeError, ValueError) as exc:
        if not args.keywords:
            sys.exit(str(exc))
        # Demo mode without a model: routing by keywords, stub agents, regex brand check.
        note = f"(no model configured: {exc})"
        provider = FakeProvider(reply=lambda _system, _messages: note)
    orchestrator = Orchestrator(
        answerer=AgentZero(brand, provider),
        router=_router(s, brand, args.keywords),
        checker=BrandChecker(brand, provider),
    )
    reply = orchestrator.handle(args.request)
    if reply.plan:
        steps = " -> ".join(st.agent for st in reply.plan.steps) or "-"
        print(f"[plan: {reply.plan.kind}, steps: {steps}]")
    print(reply.text)
    for u in reply.usages:
        _record(s, u, "agent_zero_run")
    return 0


def cmd_eval_router(s: Settings, args) -> int:
    brand = _brand(s)
    router = _router(s, brand, args.keywords)
    results = run_router_eval(router, brand.path / "evals" / "router-requests.yaml")
    for r in results:
        print(f"{'PASS' if r.passed else 'FAIL'} {r.id} expected {r.expected:<22} got {r.got}")
        if r.usage:
            log_usage(r.usage, "router_eval", s.usage_log)
    passed = sum(r.passed for r in results)
    cost = sum(cost_usd(r.usage) for r in results if r.usage)
    print(f"\n{passed}/{len(results)} routed correctly  |  ${cost:.4f}")
    return 0 if passed >= args.min_pass else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="engine", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("hello").set_defaults(fn=cmd_hello)
    sub.add_parser("validate").set_defaults(fn=cmd_validate)
    p = sub.add_parser("ask")
    p.add_argument("question")
    p.set_defaults(fn=cmd_ask)
    sub.add_parser("chat").set_defaults(fn=cmd_chat)
    p = sub.add_parser("eval-qa")
    p.add_argument("--min-pass", type=int, default=8)
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_eval_qa)
    p = sub.add_parser("brand-check")
    p.add_argument("text")
    p.add_argument("--no-llm", action="store_true", help="pattern rules only (free)")
    p.add_argument("--json", action="store_true", help="print the full JSON result")
    p.set_defaults(fn=cmd_brand_check)
    p = sub.add_parser("eval-brand-check")
    p.add_argument("--no-llm", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_eval_brand_check)
    p = sub.add_parser("run")
    p.add_argument("request")
    p.add_argument("--keywords", action="store_true", help="keyword router, no model")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("eval-router")
    p.add_argument("--keywords", action="store_true", help="keyword baseline, no model")
    p.add_argument("--min-pass", type=int, default=13)
    p.set_defaults(fn=cmd_eval_router)
    args = parser.parse_args()

    try:
        settings = get_settings()
    except ValidationError as exc:
        fields = ", ".join(str(e["loc"][0]).upper() for e in exc.errors())
        sys.exit(f"Setting problem: {fields}. Copy .env.example to .env and check it.")
    sys.exit(args.fn(settings, args))


if __name__ == "__main__":
    main()
