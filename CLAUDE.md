# CLAUDE.md

Standing rules for working in this repo.

## Goal: learning
- The main goal is LEARNING multi-agent systems and LLM engineering.
- Work issue by issue. Explain the *why* behind each design choice.
- After each issue, give a short summary of the concepts used.

## Git
- NEVER run `git commit` or `git push`. Amir commits and pushes himself, week by week.
- Don't write commit messages or prepare commits unless he asks.
- Work on `main` only. No branches.

## Confidentiality (the repo is PUBLIC)
- Never commit `brands/maison-aditi/` (git-ignored and confidential), `.env`,
  API keys, or any Brand DNA text.
- Never paste brand content into GitHub issues.

## Architecture
- `engine/` must stay brand-agnostic; `tests/test_engine_is_brand_agnostic.py`
  enforces this. Brand-specific text goes in `brands/<brand>/`.
- Every model call goes through the providers in `engine/llm.py`.
- Tests use `FakeProvider`: no network, no cost.

## Definition of done
- Run `uv run pytest` and `uv run ruff check .` before saying a task is done.
- Where a feature depends on the owner's answers, build it as "provisional"
  and say so.
