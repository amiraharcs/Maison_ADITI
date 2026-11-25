# Sprint 1 review (S1-11)

**Sprint goal:** brand knowledge, architecture and Agent Zero v0.
**Dates:** week 1 (from 25 Nov 2026).

## Demo script (about 10 minutes)

Setup: `uv sync`, then in `.env` set `BRAND=maison-aditi` and the model (`PROVIDER=anthropic` + key, or `PROVIDER=ollama`).

| # | What to show | Command | What the owner should notice |
|---|---|---|---|
| 1 | The brand is loaded from data, not code | `uv run engine hello` then `uv run engine validate` | 5 knowledge files, 34 records, each traced to a section of the Brand DNA |
| 2 | Agent Zero answers a brand question | `uv run engine ask "What is the Maison's emotional promise?"` | Answer in the Maison voice, with the source entry cited |
| 3 | It admits what it doesn't know | `uv run engine ask "What is the price of the collection?"` | "That isn't in the brand materials yet," and no invented price |
| 4 | The brand check catches off-voice copy | `uv run engine brand-check "Our most iconic scent yet, a must-have!"` | Each failed rule explained in plain words, plus a suggested rewrite |
| 5 | Good copy passes | `uv run engine brand-check "A cool brightness at first, then warmth, as if light had settled on skin."` | Score 100 |
| 6 | Agent Zero routes a two-step request | `uv run engine run "Research an art patron, then draft a personal invitation to her."` | Plan: research → crm. The second agent sees the first one's result, and the client-facing draft is brand-checked |
| 7 | It asks when a request is unclear | `uv run engine run "Do something for next week."` | One clarifying question |
| 8 | The cost of each call | (printed after every command) | Tokens and $ per call, logged to `logs/usage.jsonl` |

Without a model, steps 1, 4, 5 and 6 still run: use `--no-llm` for the brand check and `--keywords` for the router.

## Done / not done

| Issue | Status | Notes |
|---|---|---|
| #1 AI platforms and costs | Done | Claude API recommended; about $50–80/month with development |
| #2 Gaps and questions for the owner | Done, waiting on the owner | 30 questions in 9 groups sent for answers. Kept private |
| #3 Structured brand knowledge | Done | YAML plus a JSON Schema, a validator and a reusable template. The owner still has to agree on storage |
| #4 Voice rules | Done, waiting on the owner | 5 traits, 19 scorable rules, good and bad examples. Rules marked [proposed] and the examples need her review |
| #5 Repo structure | Done | Engine has no brand content (enforced by a test). Secrets in `.env`, brand data git-ignored |
| #6 Architecture | Done | Orchestrator–worker pattern, agent contracts, a hand-rolled loop on the Anthropic SDK |
| #7 Agent Zero v0 | Built, not yet tested on a real model | 10 test questions ready (target 8/10) |
| #8 Brand check | Built. Regex stage tested | Regex-only: 10/10 examples sorted correctly. The LLM judge stage needs a model |
| #9 Router | Built, not yet tested on a real model | 15 test requests. The keyword baseline gets 8/15 (target 13/15 with a model). Chain and clarify work with stub agents |
| #10 Sprint 2 priorities | Done, waiting on the owner | Content and research for Sprint 2, CRM at the start of Sprint 3 |
| #11 This review | Done, apart from owner feedback | |

**Carried over to Sprint 2:** a real-model run of #7, #8 and #9 (waiting for the client's API account), the owner's answers to #2 and her review of #4, and agreement on storage (#3).

## Token spend vs. budget

| | Tokens | Cost |
|---|---|---|
| Sprint 1 actual | 0 | **$0.00** |
| Budget (S1-01) | — | Week 1 free; about £20–30 top-up from week 2 |

Everything in Sprint 1 was built and tested with a fake model and regex checks, so no paid calls were made. The first real numbers will come from S2-01. Every call is logged per agent from now on.

## What worked

- Separating the **engine** from **brand data** early. Another brand is just a folder, and a test enforces the rule.
- Writing every rule so it can be **checked yes or no**. That made the brand check possible.
- Running **cheap checks first**. Regex rules catch most bad copy for free, before any model is called.
- A **fake model provider**. All 22 tests run in under a second with no cost and no network.

## What didn't (yet)

- No real model run yet, so the main quality numbers (8/10, 13/15) are still unmeasured.
- The **keyword router** reached only 8/15. "Research" matched the SEO keyword "search", and brand questions containing "copy" were sent to content. This shows why routing needs a model.
- The good and bad examples were drafted by us, not the owner. Until we have her approved copy, "brand fidelity" means fidelity to our reading of the Brand DNA.

## Retrospective (Amir)

_To fill in yourself. Suggested prompts:_
- What surprised me about how LLMs need context?
- What I now understand about orchestrator vs. worker agents:
- One thing I'd do differently in Sprint 2:
- A concept I want to practise more:

## Owner feedback

_To record after the demo. Each point becomes a Sprint 2 issue._

-
