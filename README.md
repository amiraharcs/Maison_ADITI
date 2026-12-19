# Maison ADITI: AI Brand Intelligence System

[![CI](https://github.com/amiraharcs/Maison_ADITI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/amiraharcs/Maison_ADITI/actions/workflows/ci.yml)

A multi-agent AI system for Maison ADITI, a private UK fine-fragrance house. It is being built during a 4-week EduEmploy micro-placement.

**Agent Zero** is the orchestrator and brand guardian. The owner talks only to Agent Zero, which routes each request to a specialist agent (content, research, SEO, competitor, CRM) and checks that the output stays true to the Maison voice.

## Plan

The work runs as four weekly Scrum sprints, each tracked as GitHub issues:

1. **Sprint 1:** brand knowledge, architecture and Agent Zero v0
2. **Sprint 2:** the priority specialist agents
3. **Sprint 3:** brand-fidelity evaluation
4. **Sprint 4:** digital growth report and roadmap

## Project layout

```
engine/            the agent engine (brand-agnostic: no brand names or text allowed)
brands/_template/  schema and starter files for adding a brand
brands/example-brand/  a fictional brand, so the engine runs on a fresh clone
brands/<brand>/    real brand data (git-ignored while the repo is public)
docs/              research, architecture and sprint notes
tests/             pytest tests
```

The active brand is picked with the `BRAND` setting. To add a brand, copy
`brands/_template/` to `brands/<name>/` and fill it in. No engine code changes.

## Setup

You need Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/amiraharcs/Maison_ADITI.git
cd Maison_ADITI
uv sync                    # creates .venv and installs everything
cp .env.example .env       # then edit BRAND (and later ANTHROPIC_API_KEY)
uv run engine hello        # prints the active brand
uv run engine validate     # checks the brand's knowledge files
```

## Using Agent Zero

Pick a model back end in `.env` with `PROVIDER`:

- `ollama`: a free local model. Install [Ollama](https://ollama.com), run `ollama pull qwen3:8b`, and keep it running. Nothing leaves your computer.
- `anthropic`: Claude. Set `ANTHROPIC_API_KEY` and `MODEL`.
- `gemini`: Google Gemini. Set `GOOGLE_API_KEY` (from aistudio.google.com) and `GEMINI_MODEL`. Web search for the research, competitor and SEO agents uses Google Search grounding, which needs billing enabled on the key's project. Costs show as $0: only Claude prices are in `engine/usage.py`.

```bash
uv run engine ask "What is the brand's positioning?"
uv run engine chat                      # conversation; type 'exit' to stop
uv run engine eval-qa                   # the 10 test questions (target: 8/10)
uv run engine brand-check "Some caption text"
uv run engine brand-check "Some text" --no-llm   # regex rules only, free
uv run engine eval-brand-check          # good vs bad examples
uv run engine run "Research X, then draft a note to them"   # full loop: route, agents, brand check
uv run engine eval-router               # 15 example requests (target: 13/15)
uv run engine eval-router --keywords    # free keyword baseline, for comparison
uv run engine content "A caption for the new candle" --platform instagram   # 3 checked drafts
uv run engine eval-content              # the brand's test briefs (target: 80% of drafts pass)
uv run engine research "An organisation or topic" --max-searches 5   # cited profile (Claude only)
uv run engine eval-research             # 5 test subjects, including one "nothing found"
uv run engine loop "Research X, then draft a note to them"   # Agent Zero's tool loop (max 6 steps)
uv run engine eval-router --loop        # score the loop's routing on the 15 requests
uv run engine eval-router --compare     # S1-09 router and the loop, side by side
uv run engine trace                     # recent runs; then: uv run engine trace <run_id>
bash scripts/demo.sh                    # the four owner journeys on the example brand, with traces
uv run engine feedback --agent content --original "..." --correction "..."   # save a lesson
uv run engine lessons                   # list lessons (brands/<brand>/lessons/L001.yaml ...)
uv run engine lessons --delete L001
uv run engine costs                     # cost by agent, model and day + monthly projection
uv run engine costs --days 7 --no-evals # last week, day-to-day use only
uv run engine competitor "A perfume house or category"   # saved to brands/<brand>/reports/competitors/
uv run engine crm brands/example-brand/test-data/clients/c001-recently-delivered.yaml   # draft only, never sent
uv run engine eval-crm --today 2026-11-25   # the 5 fictional profiles: consent + brand check
uv run engine seo "A topic" --write     # titles, metas, brief; --write hands the brief to content
uv run engine eval-fidelity             # every agent x six criteria, 3 runs each; writes a CSV score sheet
uv run engine eval-fidelity --ablation  # also without lessons/examples: what the memory layers add
uv run engine eval-fidelity --compare brands/<brand>/evals/results/fidelity-<date>.csv   # judge vs owner
```

Every model call prints its tokens and estimated cost, and appends them to `logs/usage.jsonl`.

## The owner's web page

A calm chat page, so the owner can use Agent Zero without a terminal: chat (the tool loop), a brand check for any text, and a "This is wrong" button on every reply that saves the correction as a lesson.

```bash
# in .env: WEB_PASSWORD=something-long
uv run engine web                       # http://127.0.0.1:8000, this computer only
```

The API key stays on the server; the page only talks to the local backend. Use HTTPS (a reverse proxy) before exposing it beyond your own network.

The same server also serves the **control panel** at http://127.0.0.1:8000/panel (overview, Ask Agent Zero, brand knowledge, reports, clients, API & billing), backed by a JSON API under `/api` (list it at `/openapi.json`). **API & billing** stores API keys in the macOS Keychain (checked with a free call first, never shown again; `.env` still works as the fallback), sets a monthly limit in US$ that stops every model call once reached (CLI included), picks the model for each agent, and shows usage history from the local log (with an optional cross-check against Anthropic's cost report, which needs an admin key). Panel settings live in `data/settings.json` (git-ignored). The panel has no password yet, so keep it on `127.0.0.1`. `PROVIDER=fake` runs everything offline with placeholder answers.

## Temporary demo link

A public link to the control panel through a Cloudflare quick tunnel (`*.trycloudflare.com`). The link has **no login**, so the server runs with `DEMO_ONLY=true`: only the example brand is served (any other brand gets 403), knowledge is read-only, and it refuses to start on `PROVIDER=anthropic` unless `DEMO_ACCESS_CODE` is set. With a code, every request that calls the model must send it (the panel asks once per tab), and model calls are capped per visitor per hour (`DEMO_MAX_REQUESTS_PER_VISITOR_HOUR`, default 15) and for everyone per day (`DEMO_MAX_REQUESTS_PER_DAY`, default 100). Otherwise use `PROVIDER=gemini` (free tier), `ollama` or `fake`.

```bash
brew install cloudflared          # once
./scripts/demo-tunnel.sh          # or: PROVIDER=fake ./scripts/demo-tunnel.sh (offline)
```

The script prints the link (ending in `/panel`). Anyone with it can open it. Press **Ctrl+C** to stop: the tunnel and the server both stop, and the link no longer works. Logs go to `.demo/` (git-ignored). If it says `~/.cloudflared/config.yaml` exists, rename that file first: quick tunnels won't start with it.

In the browser, check: the brand switcher lists only the example brand; Ask Agent Zero answers; adding `?brand=` with another brand to an `/api/` URL returns 403.

The script gives the server its own copy of the public brands (`.demo/brands/`): with `DEMO_ONLY=true` the app refuses to start if any other brand folder is even present.

## Always-live demo (Render)

The same demo, always on, as a Docker web service on Render's free plan. It is described in `render.yaml` and built from the `Dockerfile`. The image can't contain private brand data: `.dockerignore` keeps every brand except `_template` and `example-brand` out of the build (`tests/test_docker_context.py` checks the rules).

What protects the free Gemini key on a public link (`DEMO_ONLY=true`):
- Everything that writes is refused (403): keys, the monthly limit, models, knowledge, report status. Visitors can only look and ask.
- Per visitor (IP): 5 model requests a minute, 15 an hour, 30 a day. The IP comes from the first `X-Forwarded-For` hop, which a visitor can fake, so two limits don't depend on who is asking: 100 requests a day in total, and `DAILY_CALL_CAP` (150) model calls a day.
- Messages up to 2,000 characters, answers up to `DEMO_MAX_TOKENS` (2,000).
- CORS: only `ALLOWED_ORIGIN` may call the API from another website (unset: none).

Try it locally first (needs Docker):

```bash
docker build -t agent-demo .
docker run --rm -p 8000:8000 -e DEMO_ONLY=true -e LLM_PROVIDER=fake agent-demo
# open http://127.0.0.1:8000/panel   (LLM_PROVIDER=fake: offline, no key)
```

Put it on Render (once):
1. Push the repo to GitHub (the image only ever holds the public brands).
2. In the Render dashboard: **New > Blueprint**, pick the repo. Render reads `render.yaml`.
3. When asked, enter `GEMINI_API_KEY` (a free-tier key from Google AI Studio) and, if another site should call the API, `ALLOWED_ORIGIN` (e.g. `https://your-site.example`; leave it empty otherwise).
4. Wait for the deploy, then open `https://<service>.onrender.com/panel`. `/health` should answer `{"ok": true, "demo": true}`.

Good to know about the free plan: the service sleeps after about 15 minutes without visitors, so the first visit afterwards takes up to a minute. Its disk is temporary: the usage log, panel settings and the per-visitor counters reset on every restart or deploy (Gemini's own daily quota still applies). To take the demo down, suspend or delete the service in the dashboard.

## Development

```bash
uv run pytest              # tests
uv run ruff check .        # lint
uv run ruff format .       # format
bash scripts/check_brand_safety.sh   # the CI brand-safety check, locally
uv run pytest -m ollama    # opt-in live tests against a local Ollama model
```

CI (`.github/workflows/ci.yml`) runs lint, format check and tests on every push and pull request to main, plus a brand-safety job that fails if a private brand file, a `.env` or a PDF is tracked.

Secrets go in `.env` only (git-ignored). Never commit API keys or confidential brand documents.

## Docs

**Placement deliverables**
1. [Brand intelligence framework](docs/framework/brand-intelligence-framework.md)
2. Brand voice and knowledge system: `engine/` and the [owner guide](docs/handover/owner-guide.md)
3. Agents and workflows: `engine/agents/`, [demo script](docs/handover/demo-script.md), `scripts/demo.sh`
4. [Digital growth report](docs/growth/digital-growth-report.md) and its [executive summary](docs/growth/executive-summary.md) ([research draft with all sources](docs/growth/digital-growth-report-draft.md))
5. [Brand-fidelity evaluation](docs/evals/brand-fidelity-evaluation.md) and the [local-model run plan](docs/evals/S4-01-ollama-run.md)
6. [Roadmap](docs/roadmap.md)

**Handover:** [owner guide](docs/handover/owner-guide.md) · [setup guide](docs/handover/setup-guide.md) · [demo script](docs/handover/demo-script.md)

**Project history:** [architecture](docs/architecture.md) · [AI platforms and token costs](docs/research/S1-01-ai-platforms-and-token-costs.md) · [Sprint 2 priorities](docs/planning/sprint-2-priorities.md) · [Sprint 1 review](docs/sprints/sprint-1-review.md) · [Sprints 2-3 review](docs/sprints/sprint-2-3-review.md) · [final review](docs/sprints/final-review.md) · [what I learned](docs/learning/what-i-learned.md)

## Portfolio: what this project demonstrates

A **brand-agnostic multi-agent engine** that keeps AI output true to one brand's knowledge and voice. Any brand plugs in as a folder of plain files; the engine contains no brand text, and a test enforces that. Built during a four-week placement for a luxury client, whose confidential brand data is kept out of this public repository.

- **Orchestration:** an orchestrator-worker design. A manager agent runs a manual tool-calling loop over five specialist agents (content, research, SEO, competitor, relationship), with a step limit, chaining of results, and a structured-output router kept as a cheaper baseline.
- **Brand intelligence as data:** knowledge as validated YAML records with ids and sources, a voice checklist of scorable rules, approved examples, and lessons learnt from the owner's corrections (memory without fine-tuning).
- **Quality gate:** a two-stage brand check, free regex rules first and then an LLM judge with structured output, with one self-correction pass on failure.
- **Grounded research:** server-side web search with citations, verified in code against what was actually retrieved. Brand knowledge never goes into search queries.
- **Safety in code, not prompts:** consent rules, pseudonymisation of personal data before any model call, drafts-only output, a configurable discovery boundary, and a CI job that fails if confidential files are tracked.
- **Evaluation:** six criteria with a 1-5 rubric, an LLM judge anchored by a human score sheet, consistency over repeated runs, edit distance to approved versions, and an ablation of the memory layers.
- **Operations:** a provider layer (Claude, a local Ollama model, and a fake for tests), cost tracking with cache-aware pricing, per-request traces, a FastAPI web page for a non-technical user, Docker, and GitHub Actions CI.
- **Tested without spending:** 150+ tests run in about a second with a scripted fake model, with no network and no cost.

**Stack:** Python 3.12, uv, Pydantic, the Anthropic SDK, FastAPI, pytest, ruff, GitHub Actions, Docker.
