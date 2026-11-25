# Sprint 2 priorities (S1-10)

**Status:** recommendation, waiting for the owner's agreement.

## Scoring

Each agent is scored 1–5 (5 = best for us). For effort, cost and data, 5 means *low* effort, *low* cost, or *no extra data needed*.

| Agent | Business value | Effort | Token cost | Data needed | Total | Notes |
|---|---|---|---|---|---|---|
| **Content** | 5 | 4 | 4 | 4 | **17** | Used most often, and it's the clearest showcase of brand fidelity (the brief's central test). Needs only the knowledge and voice we already have, plus example copy from the owner. |
| **Research** | 5 | 3 | 3 | 4 | **15** | The launch is relationship-led (introductions, collectors, cultural circles), so profiling a person or organisation before an introduction saves real time. Needs web search. |
| **CRM / relationship** | 4 | 3 | 5 | 1 | **13** | High value for the after-note and follow-up rituals, but it needs a client record format and test data, and we need agreement on GDPR. The brief puts "integration with CRM" in week 3. |
| **Competitor** | 3 | 3 | 3 | 4 | **13** | Feeds the Digital Growth report (week 3–4). Used occasionally, not daily. |
| **SEO / discovery** | 2 | 4 | 4 | 3 | **13** | The Maison prefers being discovered to being advertised, so SEO value is limited until the owner sets the boundary (question 20). |

## Ranking and picks

1. **Content agent (Sprint 2).** It has the highest value and builds directly on the brand check, which becomes its quality gate.
2. **Research agent (Sprint 2).** It supports the relationship-led launch, and it's the first agent with a real tool (web search), which teaches the tool-use loop.
3. **CRM agent (start of Sprint 3).** It waits for the client-record format and fictional test profiles (questions 21–24). It chains naturally after research.

Competitor and SEO come in Sprint 3, alongside the Digital Growth report.

**Question for the owner:** which weekly tasks take her the most time today? If her answer is "follow-ups with clients", CRM moves up to Sprint 2 in place of research.

## Draft Sprint 2 issues

These are drafts, to be created on GitHub once the owner agrees.

- **[S2-01] Get the real model running.** Connect to the client's Anthropic account, run `eval-qa`, `eval-brand-check` and `eval-router` with a real model, and tune the prompts until they hit their targets (8/10, 10/10, 13/15).
- **[S2-02] Content agent v1.** Captions, hooks, short-form ideas and platform adaptations from an idea or subject. Use the archetype as internal guidance only, return 3 drafts, and brand-check each one with one revision.
- **[S2-03] Owner example copy as few-shot examples.** Load the owner's approved examples (question 1) into the content agent and the brand check, and measure the change in brand-check scores.
- **[S2-04] Research agent v1.** Use the web search tool, output who/what, relevance, connection and next step, cite sources, and never invent details about people.
- **[S2-05] Switch the router to native tool calling.** Specialists become tools of Agent Zero, and we compare accuracy with the S1-09 structured-output router.
- **[S2-06] Feedback loop v0.** Turn an owner's correction into a saved lesson in `brands/<brand>/lessons/` that Agent Zero loads.
- **[S2-07] Token cost report.** A summary of `logs/usage.jsonl` per agent and per day, compared with the S1-01 budget.
