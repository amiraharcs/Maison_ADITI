#!/usr/bin/env bash
# Golden-path demo (S4-03): the four owner journeys through Agent Zero, on the example brand,
# each followed by its trace. Needs a model in .env:
#   PROVIDER=anthropic + ANTHROPIC_API_KEY   all four journeys (research, competitor and SEO
#                                            use Claude's web search)
#   PROVIDER=ollama                          journey 3 fully; 1, 2 and 4 stop at the web-search
#                                            step and say why
# Cost on Claude Haiku: a few cents, mostly web searches.
set -euo pipefail
cd "$(dirname "$0")/.."
export BRAND="${BRAND:-example-brand}"

journey() {  # $1 = title, $2 = request
  echo
  echo "================================================================"
  echo "  $1"
  echo "  > $2"
  echo "================================================================"
  uv run engine loop "$2"
  echo
  echo "--- trace ---"
  uv run engine trace "$(uv run engine trace | head -1)"
}

journey "1. SEO brief -> content draft -> brand check" \
  "Write a journal piece about slow candle making for our website."
journey "2. Competitor -> content ideas" \
  "What are small independent candle studios doing online, and what three content ideas should we take from it?"
journey "3. CRM follow-up on fictional test data -> brand check" \
  "Prepare a follow-up for client C001."
journey "4. Research -> meeting briefing" \
  "Research the Crafts Council before my meeting with them next week, and give me a short briefing."

echo
uv run engine costs --days 1
