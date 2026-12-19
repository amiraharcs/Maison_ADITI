"""Command line entry point: `uv run engine <command>`.

hello                      show the active brand and settings
validate                   check the brand's knowledge files
ask "question"             ask Agent Zero one question
chat                       talk to Agent Zero (type 'exit' to stop)
eval-qa                    run Agent Zero's test questions
brand-check "text"         score a text for voice and facts
eval-brand-check           run the brand check on the good/bad examples
run "request"              full loop: route, run the agents, brand check
eval-router                run the router's test requests
content "brief"            write 3 brand-checked drafts and pick the best
eval-content               run the content agent on the brand's test briefs
research "subject"         profile a person, organisation or topic, with sources
eval-research              run the research agent on the brand's test subjects
loop "request"             Agent Zero's tool-calling loop over the specialist agents
feedback --agent A --original "..." --correction "..."   save a correction as a lesson
lessons [--delete L001]    list the saved lessons, or delete one
costs [--days N]           token cost by agent, model and day, with a monthly projection
competitor "house"         competitor report with sources, saved as Markdown
crm record.yaml ["goal"]   next step and a draft message for one client (never sent)
eval-crm                   run the CRM agent on the brand's fictional test profiles
seo "topic" [--write]      search intent, titles, metas and a brief; --write chains to content
eval-fidelity              score every agent on the six brand-fidelity criteria
web                        the owner's web page (needs WEB_PASSWORD in .env)
trace [run_id]             a run's timeline: agents, models, tokens, cost, brand scores
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

import yaml
from pydantic import ValidationError

from engine import __version__, fidelity, trace
from engine.agents.agent_zero import AgentZero
from engine.agents.agent_zero_loop import AgentZeroLoop, LoopRouter
from engine.agents.brand_check import BrandChecker, BrandCheckResult
from engine.agents.competitor import CompetitorAgent
from engine.agents.content import PLATFORMS, ContentAgent
from engine.agents.crm import CRM_GOAL, NO_CONSENT, CRMAgent, load_record
from engine.agents.orchestrator import Orchestrator
from engine.agents.research import ResearchAgent
from engine.agents.router import KeywordRouter, LLMRouter
from engine.agents.seo import SEOAgent, content_task
from engine.agents.specialists import get_agents
from engine.brand import Brand, BrandNotFoundError, load_brand
from engine.config import Settings, get_settings
from engine.contracts import Task
from engine.costs import format_report, read_rows, since_days, summarise
from engine.evals import run_content_eval, run_qa, run_router_eval
from engine.lessons import AGENTS, learn, store_for
from engine.llm import FakeProvider, LLMProvider, Usage, get_provider
from engine.models import ModelPicker
from engine.usage import cost_usd, describe, log_usage
from engine.validate import validate_knowledge


def _brand(settings: Settings) -> Brand:
    try:
        return load_brand(settings.brand_dir)
    except BrandNotFoundError as exc:
        sys.exit(str(exc))


def _provider(settings: Settings, agent: str | None = None) -> LLMProvider:
    """The provider for `agent`: its model saved in the panel (engine/models.py), or the
    configured one. Every provider is wrapped in the BudgetGuard (engine/budget.py)."""
    try:
        base = get_provider(settings)
        return ModelPicker(settings, base)(agent) if agent else base
    except (RuntimeError, ValueError) as exc:
        sys.exit(str(exc))


def _record(settings: Settings, usage: Usage | None, agent: str) -> None:
    if usage is None:
        return
    print(f"  {describe(usage)}")
    log_usage(usage, agent, settings.usage_log)


def cmd_hello(s: Settings, args) -> int:
    brand = _brand(s)
    if s.provider == "gemini":
        model, key = s.gemini_model, f"Google key: {'set' if s.google_api_key else 'not set'}"
    else:
        model = s.model if s.provider == "anthropic" else s.ollama_model
        key = f"Anthropic key: {'set' if s.anthropic_api_key else 'not set'}"
    print(f"Hello from the engine v{__version__}.")
    print(f"Active brand: {brand.config.display_name} ({brand.config.id})")
    print(f"Knowledge: {len(brand.knowledge)} files, {brand.record_count} records")
    print(f"Provider: {s.provider} ({model})  |  {key}")
    return 0


def cmd_validate(s: Settings, args) -> int:
    schema = s.brands_dir / "_template" / "knowledge.schema.json"
    problems = validate_knowledge(s.brand_dir / "knowledge", schema)
    for p in problems:
        print(f"FAIL {p}")
    print("All knowledge files valid." if not problems else f"{len(problems)} problem(s).")
    return 1 if problems else 0


def cmd_ask(s: Settings, args) -> int:
    agent = AgentZero(_brand(s), _provider(s, "agent_zero"))
    completion = agent.ask(args.question)
    print(completion.text)
    _record(s, completion.usage, "agent_zero")
    return 0


def cmd_chat(s: Settings, args) -> int:
    brand = _brand(s)
    agent = AgentZero(brand, _provider(s, "agent_zero"))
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
    agent = AgentZero(brand, _provider(s, "agent_zero"))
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
    checker = BrandChecker(brand, None if args.no_llm else _provider(s, "brand_check"))
    result = checker.check(args.text, use_llm=not args.no_llm)
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        _print_check(result)
    _record(s, checker.last_usage, "brand_check")
    return 0 if result.passed else 1


def cmd_eval_brand_check(s: Settings, args) -> int:
    brand = _brand(s)
    checker = BrandChecker(brand, None if args.no_llm else _provider(s, "brand_check"))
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
    provider = _provider(s, "agent_zero")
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
    # Real agents need a real model; the keyword demo keeps the stubs.
    # The keyword demo keeps the stubs and one provider (perhaps the no-model fallback).
    pick = (lambda _agent: provider) if args.keywords else ModelPicker(s, provider)
    agents = get_agents() if args.keywords else get_agents(brand, provider, pick)
    orchestrator = Orchestrator(
        answerer=AgentZero(brand, pick("agent_zero")),
        router=_router(s, brand, args.keywords),
        checker=BrandChecker(brand, pick("brand_check")),
        agents=agents,
    )
    reply = orchestrator.handle(args.request)
    if reply.plan:
        steps = " -> ".join(st.agent for st in reply.plan.steps) or "-"
        print(f"[plan: {reply.plan.kind}, steps: {steps}]")
    print(reply.text)
    agent_usages = {id(u): r.agent for r in reply.results for u in r.usages}
    for u in reply.usages:
        _record(s, u, agent_usages.get(id(u), "agent_zero_run"))
    return 0


def _eval_routing(s: Settings, brand: Brand, router, label: str):
    results = run_router_eval(router, brand.path / "evals" / "router-requests.yaml")
    for r in results:
        if r.usage:
            log_usage(r.usage, f"{label}_eval", s.usage_log)
    return results


def cmd_eval_router(s: Settings, args) -> int:
    brand = _brand(s)
    if args.compare:
        # Same 15 requests through both designs. The loop runs with stub specialists, so
        # only the routing decisions are paid for.
        planned = _eval_routing(s, brand, _router(s, brand, False), "router")
        loop = AgentZeroLoop(brand, _provider(s, "agent_zero"), agents=get_agents())
        adaptive = _eval_routing(s, brand, LoopRouter(loop), "loop")
        print(f"{'':4} {'expected':<22} {'router (S1-09)':<24} loop (S2-05)")
        for a, b in zip(planned, adaptive, strict=True):
            ra = ("ok " if a.passed else "X  ") + a.got
            rb = ("ok " if b.passed else "X  ") + b.got
            print(f"{a.id:4} {a.expected:<22} {ra:<24} {rb}")
        for name, rs in (("router", planned), ("loop", adaptive)):
            cost = sum(cost_usd(r.usage) for r in rs if r.usage)
            print(f"{name:>6}: {sum(r.passed for r in rs)}/{len(rs)} correct  |  ${cost:.4f}")
        return 0 if sum(r.passed for r in adaptive) >= args.min_pass else 1

    if args.loop:
        router = LoopRouter(AgentZeroLoop(brand, _provider(s, "agent_zero"), agents=get_agents()))
    else:
        router = _router(s, brand, args.keywords)
    results = _eval_routing(s, brand, router, "loop" if args.loop else "router")
    for r in results:
        print(f"{'PASS' if r.passed else 'FAIL'} {r.id} expected {r.expected:<22} got {r.got}")
    passed = sum(r.passed for r in results)
    cost = sum(cost_usd(r.usage) for r in results if r.usage)
    print(f"\n{passed}/{len(results)} routed correctly  |  ${cost:.4f}")
    return 0 if passed >= args.min_pass else 1


def cmd_loop(s: Settings, args) -> int:
    brand = _brand(s)
    provider = _provider(s)
    pick = ModelPicker(s, provider)
    loop = AgentZeroLoop(
        brand,
        pick("agent_zero"),
        agents=get_agents(brand, provider, pick),
        checker=BrandChecker(brand, pick("brand_check")),
        max_steps=args.max_steps,
        trace_dir=s.runs_dir,
    )
    reply = loop.handle(args.request)
    for i, (agent, goal) in enumerate(reply.calls, start=1):
        print(f"[{i}] {agent}: {goal}")
    for r in reply.results:
        print(f"\n--- {r.agent} ({r.task_id}) ---\n{r.output.get('text', '').strip()}")
        if r.task_id in reply.checks:
            c = reply.checks[r.task_id]
            print(f"  brand check: {'pass' if c.passed else 'FLAGGED'} ({c.score}/100)")
    print(f"\nagent zero [{reply.kind}, {reply.steps} steps]> {reply.text}")
    print(f"\n(trace: uv run engine trace {reply.run_id})")
    by_usage = {id(u): r.agent for r in reply.results for u in r.usages}
    for u in reply.usages:
        _record(s, u, by_usage.get(id(u), "agent_zero_loop"))
    return 0


def _print_drafts(output: dict) -> None:
    for i, d in enumerate(output.get("drafts", [])):
        mark = "*" if i == output.get("best") else " "
        note = "revised" if d["revised"] else "first draft"
        verdict = "PASS" if d["passed"] else "FAIL"
        print(f"\n{mark} Draft {i + 1}  [{verdict} {d['score']}/100, {note}]")
        print(f"  {d['text'].strip()}")
        print(f"  why: {d['rationale']}")


def cmd_content(s: Settings, args) -> int:
    brand = _brand(s)
    provider = _provider(s, "content")
    checker = BrandChecker(brand, None if args.no_llm_check else _provider(s, "brand_check"))
    agent = ContentAgent(brand, provider, checker, use_llm_check=not args.no_llm_check)
    context = {"platform": args.platform} if args.platform else {}
    result = agent.run(Task(task_id="c1", agent="content", goal=args.brief, context=context))
    print(f"[platform: {result.output.get('platform')}]")
    _print_drafts(result.output)
    for q in result.open_questions:
        print(f"  open question: {q}")
    print()
    for u in result.usages:
        _record(s, u, "content")
    passed = result.output.get("brand_check", {}).get("passed", False)
    return 0 if passed else 1


def cmd_eval_content(s: Settings, args) -> int:
    brand = _brand(s)
    provider = _provider(s, "content")
    checker = BrandChecker(brand, None if args.no_llm_check else _provider(s, "brand_check"))
    agent = ContentAgent(brand, provider, checker, use_llm_check=not args.no_llm_check)
    results = run_content_eval(agent, brand.path / "evals" / "content-briefs.yaml")
    drafts = first = after = 0
    cost = 0.0
    for r in results:
        print(f"{'PASS' if r.best_passed else 'FAIL'} {r.id} [{r.platform}] {r.brief}")
        if args.verbose or not r.best_passed:
            print(f"     best: {r.best_text.strip()[:300]}")
        drafts += len(r.drafts)
        first += sum(d["first_pass"] for d in r.drafts)
        after += sum(d["passed"] for d in r.drafts)
        for u in r.usages:
            log_usage(u, "content_eval", s.usage_log)
            cost += cost_usd(u)

    def pct(n: int) -> float:
        return 100 * n / drafts if drafts else 0

    best = sum(r.best_passed for r in results)
    print(
        f"\ndrafts passing: {first}/{drafts} first time ({pct(first):.0f}%), "
        f"{after}/{drafts} after one revision ({pct(after):.0f}%)"
    )
    print(f"briefs with a passing best draft: {best}/{len(results)}  |  ${cost:.4f}")
    return 0 if pct(after) >= args.min_pct else 1


def _research_agent(s: Settings, args) -> ResearchAgent:
    agent = ResearchAgent(_brand(s), _provider(s, "research"), max_searches=args.max_searches)
    return agent


def _run_research(s: Settings, agent: ResearchAgent, subject: str, task_id: str):
    try:
        result = agent.run(Task(task_id=task_id, agent="research", goal=subject))
    except NotImplementedError as exc:
        sys.exit(str(exc))
    for u in result.usages:
        _record(s, u, "research")
    return result


def cmd_research(s: Settings, args) -> int:
    result = _run_research(s, _research_agent(s, args), args.subject, "r1")
    print(result.output["text"])
    if result.output["search_errors"]:
        print(f"\n  search errors: {', '.join(result.output['search_errors'])}")
    return 0


def cmd_eval_research(s: Settings, args) -> int:
    brand = _brand(s)
    agent = _research_agent(s, args)
    items = yaml.safe_load((brand.path / "evals" / "research-subjects.yaml").read_text())
    correct = 0
    for item in items["subjects"]:
        result = _run_research(s, agent, item["subject"], item["id"])
        out = result.output
        expected = item.get("expect_found", True)
        ok = out["found_reliable_information"] == expected
        correct += ok
        label = "found" if out["found_reliable_information"] else "nothing found"
        print(
            f"{'ok  ' if ok else 'MISS'} {item['id']} {label}, {len(out['sources'])} sources, "
            f"{len(out['unverified'])} unverified  |  {item['subject']}"
        )
        if args.verbose:
            print("     " + out["text"].replace("\n", "\n     "))
    total = len(items["subjects"])
    print(f"\n{correct}/{total} matched the expected found / nothing-found outcome")
    return 0 if correct == total else 1


def cmd_feedback(s: Settings, args) -> int:
    brand = _brand(s)
    store = store_for(brand.path)
    lesson, usage = learn(
        _provider(s, "agent_zero"),
        brand.config.display_name,
        args.agent,
        args.original,
        args.correction,
        store,
    )
    print(f"Saved {lesson.id} for {lesson.agent}: {lesson.lesson}")
    if lesson.applies_when:
        print(f"  applies when: {lesson.applies_when}")
    if lesson.approved_example:
        print(f"  approved example: {lesson.approved_example}")
    print(f"  file: {store.folder / (lesson.id + '.yaml')}")
    _record(s, usage, "lessons")
    return 0


def cmd_lessons(s: Settings, args) -> int:
    store = store_for(_brand(s).path)
    if args.delete:
        if not store.delete(args.delete):
            print(f"No lesson {args.delete}.")
            return 1
        print(f"Deleted {args.delete}.")
        return 0
    lessons = store.all()
    for lesson in lessons:
        print(f"{lesson.id} [{lesson.agent}] {lesson.created}  {lesson.lesson}")
    print(f"\n{len(lessons)} lesson(s) in {store.folder}" if lessons else "No lessons yet.")
    return 0


def cmd_costs(s: Settings, args) -> int:
    since = since_days(args.days) if args.days else None
    report = summarise(read_rows(s.usage_log), since=since, include_evals=not args.no_evals)
    print(format_report(report, s.budget_low_usd, s.budget_high_usd))
    if args.no_evals:
        print("(eval runs excluded: this is the day-to-day running cost)")
    return 0


def cmd_competitor(s: Settings, args) -> int:
    agent = CompetitorAgent(
        _brand(s),
        _provider(s, "competitor"),
        max_searches=args.max_searches,
        save_reports=not args.no_save,
    )
    try:
        result = agent.run(Task(task_id="k1", agent="competitor", goal=args.subject))
    except NotImplementedError as exc:
        sys.exit(str(exc))
    print(result.output["text"])
    if result.output["report_path"]:
        print(f"Saved: {result.output['report_path']}")
    for u in result.usages:
        _record(s, u, "competitor")
    return 0


def _crm_agent(s: Settings, args) -> CRMAgent:
    brand = _brand(s)
    provider = _provider(s, "crm")
    checker = BrandChecker(brand, None if args.no_llm_check else _provider(s, "brand_check"))
    return CRMAgent(brand, provider, checker, use_llm_check=not args.no_llm_check)


def _run_crm(s: Settings, agent: CRMAgent, path, goal: str, today: str | None):
    record = load_record(path)
    context = {"client_record": record, **({"today": today} if today else {})}
    result = agent.run(Task(task_id=record.client_id, agent="crm", goal=goal, context=context))
    for u in result.usages:
        # Only token counts reach logs/usage.jsonl: no name, no id, no record content.
        _record(s, u, "crm")
    return record, result


def cmd_crm(s: Settings, args) -> int:
    _, result = _run_crm(s, _crm_agent(s, args), args.record, args.goal, args.today)
    print(result.output["text"])
    check = result.output.get("brand_check")
    if check:
        print(f"\n  brand check: {'pass' if check['passed'] else 'FLAGGED'} ({check['score']}/100)")
    return 0


def cmd_eval_crm(s: Settings, args) -> int:
    brand = _brand(s)
    agent = _crm_agent(s, args)
    files = sorted((brand.path / "test-data" / "clients").glob("*.yaml"))
    ok_all = True
    for path in files:
        record, result = _run_crm(s, agent, path, CRM_GOAL, args.today)
        out = result.output
        consent_ok = (out["channel"] in record.consent) if out["channel"] else True
        if not record.consent:
            consent_ok = out["next_action"] == NO_CONSENT and not out["draft_message"]
        check = out.get("brand_check")
        brand_ok = check is None or check["passed"]
        ok = consent_ok and brand_ok
        ok_all &= ok
        draft = "draft" if out["draft_message"] else "no draft"
        verdict = "" if check is None else f", brand {check['score']}/100"
        print(f"{'ok  ' if ok else 'FAIL'} {path.stem}: {out['channel'] or '-'}, {draft}{verdict}")
        if args.verbose or not ok:
            print("     " + out["text"].replace("\n", "\n     "))
    verdict = "All" if ok_all else "Not all"
    print(f"\n{verdict} {len(files)} profiles respected consent and the brand check.")
    return 0 if ok_all else 1


def cmd_seo(s: Settings, args) -> int:
    brand = _brand(s)
    provider = _provider(s, "seo")
    checker = BrandChecker(brand, None if args.no_llm_check else _provider(s, "brand_check"))
    agent = SEOAgent(
        brand,
        provider,
        checker,
        use_llm_check=not args.no_llm_check,
        max_searches=args.max_searches,
    )
    try:
        result = agent.run(Task(task_id="s1", agent="seo", goal=args.topic))
    except NotImplementedError as exc:
        sys.exit(str(exc))
    print(result.output["text"])
    for u in result.usages:
        _record(s, u, "seo")

    task = content_task(result)
    if args.write and task:
        # The chain: the SEO brief becomes the content agent's task.
        writer = ContentAgent(brand, provider, checker, use_llm_check=not args.no_llm_check)
        written = writer.run(task)
        print("\n=== content agent, from the brief ===")
        _print_drafts(written.output)
        for u in written.usages:
            _record(s, u, "content")
    return 0


def cmd_eval_fidelity(s: Settings, args) -> int:
    brand = _brand(s)
    results_dir = brand.path / "evals" / "results"  # inside the (private) brand folder
    if args.compare:
        gaps = fidelity.compare_sheet(args.compare)
        if not gaps:
            print("No owner scores in that sheet yet.")
            return 1
        print(f"{'criterion':<22}{'rows':>6}{'mean gap':>10}{'within 1':>10}")
        for c, g in gaps.items():
            print(f"{c:<22}{g['rows']:>6}{g['mean_gap']:>10.2f}{g['within_one']:>10.0%}")
        return 0

    rubric = fidelity.load_rubric(brand)
    tasks = [t for t in fidelity.load_tasks(brand) if not args.agents or t.agent in args.agents]
    provider = _provider(s)
    print(f"{len(tasks)} tasks x {args.runs} runs, each judged once ...")
    results = _fidelity_pass(s, brand, rubric, tasks, provider, args.runs, "with memory")
    if not results:
        return 1

    table = fidelity.agent_table(results, rubric)
    costs = fidelity.cost_per_task(results)
    print("\n" + fidelity.markdown_table(table, rubric, costs))
    day = date.today().isoformat()
    sheet = fidelity.write_sheet(results, rubric, results_dir / f"fidelity-{day}.csv")
    data = fidelity.save_json(results, results_dir / f"fidelity-{day}.json")
    total = sum(cost_usd(u) for r in results for u in r.usages)
    print(f"\nTotal ${total:.4f}. Owner score sheet: {sheet}\nFull results: {data}")
    estimated = sum("estimated" in r.sources.get("human_editing", "") for r in results)
    if estimated:
        print(
            f"Human editing was estimated by the judge for {estimated} task(s) "
            "(no approved version)."
        )

    if args.ablation:
        # The same tasks with the memory layers (lessons, approved examples) switched off.
        size = fidelity.memory_size(brand)
        print(f"\nAblation: memory holds {size}.")
        if not any(size.values()):
            print("Nothing in the memory layers yet, so the ablation would measure nothing.")
            return 0
        off = brand.model_copy(update={"memory_enabled": False})
        without = _fidelity_pass(s, off, rubric, tasks, provider, args.runs, "without memory")
        print("\nWith memory minus without (positive = the memory layers help):")
        print(fidelity.ablation_table(table, fidelity.agent_table(without, rubric), rubric))
        fidelity.save_json(without, results_dir / f"fidelity-{day}-no-memory.json")
    return 0


def _fidelity_pass(s: Settings, brand: Brand, rubric, tasks, provider, runs: int, label: str):
    judge = fidelity.FidelityJudge(brand, provider, rubric)
    runner = fidelity.make_runner(brand, provider)
    results = []
    print(f"--- {label}")
    for task in tasks:
        try:
            r = fidelity.evaluate_task(task, runner, judge, rubric, runs)
        except NotImplementedError as exc:  # e.g. web search on Ollama
            print(f"skip {task.id}: {exc}")
            continue
        results.append(r)
        for u in r.usages:
            log_usage(u, f"{task.agent}_fidelity_eval", s.usage_log)
        cost = sum(cost_usd(u) for u in r.usages)
        scores = "  ".join(f"{k}={v:g}" for k, v in r.scores.items())
        print(f"{task.id:<7} {task.agent:<11} {scores}  ${cost:.4f}")
    return results


def cmd_web(s: Settings, args) -> int:
    if s.web_password is None or not s.web_password.get_secret_value():
        sys.exit("Set WEB_PASSWORD in .env first: the page is password-protected.")
    import uvicorn

    from engine.web.app import create_app

    app = create_app(
        _brand(s),
        _provider(s),
        s.web_password.get_secret_value(),
        s.usage_log,
        s.runs_dir,
        settings=s,
    )
    if args.host not in ("127.0.0.1", "localhost"):
        print(
            "Warning: reachable from other machines. Use HTTPS (a reverse proxy) beyond your LAN."
        )
    print(f"Agent Zero is at http://{args.host}:{args.port}  (Ctrl+C to stop)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_trace(s: Settings, args) -> int:
    if not args.run_id:
        runs = trace.recent(s.runs_dir)
        print("\n".join(runs) if runs else 'No traced runs yet. Try: engine loop "..."')
        return 0
    try:
        rows = trace.read(s.runs_dir, args.run_id)
    except FileNotFoundError as exc:
        sys.exit(str(exc))
    print(trace.timeline(rows))
    return 0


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
    p.add_argument("--loop", action="store_true", help="score the tool loop instead")
    p.add_argument("--compare", action="store_true", help="router and loop side by side")
    p.add_argument("--min-pass", type=int, default=13)
    p.set_defaults(fn=cmd_eval_router)
    p = sub.add_parser("loop")
    p.add_argument("request")
    p.add_argument("--max-steps", type=int, default=6)
    p.set_defaults(fn=cmd_loop)
    p = sub.add_parser("content")
    p.add_argument("brief")
    p.add_argument("--platform", choices=sorted(PLATFORMS), help="default: guessed from brief")
    p.add_argument("--no-llm-check", action="store_true", help="regex brand check only")
    p.set_defaults(fn=cmd_content)
    p = sub.add_parser("eval-content")
    p.add_argument("--no-llm-check", action="store_true", help="regex brand check only")
    p.add_argument("--min-pct", type=float, default=80, help="target %% of drafts passing")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_eval_content)
    for name, fn in (("research", cmd_research), ("eval-research", cmd_eval_research)):
        p = sub.add_parser(name)
        if name == "research":
            p.add_argument("subject")
        else:
            p.add_argument("-v", "--verbose", action="store_true")
        p.add_argument("--max-searches", type=int, default=5, help="cost cap (default 5)")
        p.set_defaults(fn=fn)
    p = sub.add_parser("feedback")
    p.add_argument("--agent", required=True, choices=AGENTS)
    p.add_argument("--original", required=True, help="the text the agent produced")
    p.add_argument("--correction", required=True, help="your rewrite and/or comment")
    p.set_defaults(fn=cmd_feedback)
    p = sub.add_parser("lessons")
    p.add_argument("--delete", metavar="ID", help="e.g. L001")
    p.set_defaults(fn=cmd_lessons)
    p = sub.add_parser("costs")
    p.add_argument("--days", type=int, help="only the last N days")
    p.add_argument("--no-evals", action="store_true", help="leave out eval runs")
    p.set_defaults(fn=cmd_costs)
    p = sub.add_parser("competitor")
    p.add_argument("subject", help="a house, or a category such as 'niche perfume houses'")
    p.add_argument("--max-searches", type=int, default=5, help="cost cap (default 5)")
    p.add_argument("--no-save", action="store_true", help="print only, don't save the report")
    p.set_defaults(fn=cmd_competitor)
    p = sub.add_parser("crm")
    p.add_argument("record", type=Path, help="a client record YAML file")
    p.add_argument("goal", nargs="?", default=CRM_GOAL)
    for q in (p, crm_eval := sub.add_parser("eval-crm")):
        q.add_argument("--today", help="pretend today is YYYY-MM-DD (for test profiles)")
        q.add_argument("--no-llm-check", action="store_true", help="regex brand check only")
    crm_eval.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_crm)
    crm_eval.set_defaults(fn=cmd_eval_crm)
    p = sub.add_parser("seo")
    p.add_argument("topic")
    p.add_argument("--write", action="store_true", help="pass the brief to the content agent")
    p.add_argument("--max-searches", type=int, default=3, help="cost cap (default 3)")
    p.add_argument("--no-llm-check", action="store_true", help="regex brand check only")
    p.set_defaults(fn=cmd_seo)
    p = sub.add_parser("eval-fidelity")
    p.add_argument("--runs", type=int, default=3, help="runs per task, for consistency")
    p.add_argument("--agents", nargs="+", help="only these agents (e.g. content crm)")
    p.add_argument("--compare", type=Path, metavar="SHEET", help="judge vs owner scores in a CSV")
    p.add_argument("--ablation", action="store_true", help="also run without lessons/examples")
    p.set_defaults(fn=cmd_eval_fidelity)
    p = sub.add_parser("web")
    p.add_argument("--host", default="127.0.0.1", help="default: this computer only")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(fn=cmd_web)
    p = sub.add_parser("trace")
    p.add_argument("run_id", nargs="?", help="omit to list recent runs")
    p.set_defaults(fn=cmd_trace)
    args = parser.parse_args()

    try:
        settings = get_settings()
    except ValidationError as exc:
        fields = ", ".join(str(e["loc"][0]).upper() for e in exc.errors())
        sys.exit(f"Setting problem: {fields}. Copy .env.example to .env and check it.")
    try:
        sys.exit(args.fn(settings, args))
    except RuntimeError as exc:  # model back-end problems: show the message, not a traceback
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
