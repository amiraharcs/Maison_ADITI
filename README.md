# Maison ADITI: AI Brand Intelligence System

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
```

Every model call prints its tokens and estimated cost, and appends them to `logs/usage.jsonl`.

## Development

```bash
uv run pytest              # tests
uv run ruff check .        # lint
uv run ruff format .       # format
```

Secrets go in `.env` only (git-ignored). Never commit API keys or confidential brand documents.

## Docs

- [Architecture](docs/architecture.md) (Sprint 1, issue #6)
- [Sprint 2 priorities](docs/planning/sprint-2-priorities.md) (issue #10)
- [Sprint 1 review](docs/sprints/sprint-1-review.md) (issue #11)

- [AI platforms, models and token costs](docs/research/S1-01-ai-platforms-and-token-costs.md) (Sprint 1, issue #1)
