"""Run traces: one file per request, one line per step (S4-03).

Every request through Agent Zero's loop gets a run_id. Each step is appended to
logs/runs/<run_id>.jsonl as it happens, so a run that fails halfway still leaves a trace.

Like logs/usage.jsonl, a trace holds metadata only: which agent ran, on which model, how
many tokens, what it cost, how long it took and the brand-check score. Never the outputs
or record content. The request and each step's goal are kept, shortened, so a timeline is
readable; keep client names out of requests (use client ids).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from engine.llm import Usage
from engine.usage import cost_usd

GOAL_CHARS = 120


def new_run_id() -> str:
    """Sortable by time, unique enough for one machine: 20261125-153012-a1b2c3."""
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def short(text: str, limit: int = GOAL_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def usage_fields(usages: list[Usage]) -> dict:
    return {
        "model": ", ".join(dict.fromkeys(f"{u.provider}:{u.model}" for u in usages)) or "-",
        "calls": len(usages),
        "input_tokens": sum(
            u.input_tokens + u.cache_read_tokens + u.cache_write_tokens for u in usages
        ),
        "output_tokens": sum(u.output_tokens for u in usages),
        "web_searches": sum(u.web_searches for u in usages),
        "cost_usd": round(sum(cost_usd(u) for u in usages), 6),
        "seconds": round(sum(u.seconds for u in usages), 2),
    }


class Trace:
    def __init__(self, folder: Path, run_id: str | None = None):
        self.run_id = run_id or new_run_id()
        self.path = folder / f"{self.run_id}.jsonl"
        folder.mkdir(parents=True, exist_ok=True)

    def write(self, event_type: str, **fields) -> None:
        row = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "type": event_type,
            **fields,
        }
        with self.path.open("a") as f:
            f.write(json.dumps(row) + "\n")


def read(folder: Path, run_id: str) -> list[dict]:
    path = folder / f"{run_id}.jsonl"
    if not path.exists() or "/" in run_id or ".." in run_id:
        raise FileNotFoundError(f"No trace {run_id!r} in {folder}")
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def recent(folder: Path, limit: int = 10) -> list[str]:
    if not folder.exists():
        return []
    return sorted((p.stem for p in folder.glob("*.jsonl")), reverse=True)[:limit]


def timeline(rows: list[dict]) -> str:
    """A readable timeline of one run."""
    lines = []
    total_cost = total_seconds = 0.0
    for r in rows:
        clock = r["time"][11:19]
        if r["type"] == "request":
            lines.append(f"{clock}  request   {r['request']}")
        elif r["type"] in ("model", "tool"):
            total_cost += r.get("cost_usd", 0)
            total_seconds += r.get("seconds", 0)
            tokens = f"{r.get('input_tokens', 0)}→{r.get('output_tokens', 0)} tok"
            extra = f", {r['web_searches']} searches" if r.get("web_searches") else ""
            took = f", {r['seconds']:.1f}s" if r.get("seconds") else ""
            meta = f"[{r.get('model', '-')}, {tokens}{extra}, ${r.get('cost_usd', 0):.4f}{took}]"
            if r["type"] == "model":
                asked = ", ".join(r.get("tool_calls", [])) or "reply"
                lines.append(f"{clock}  step {r['step']:<4} agent_zero -> {asked}  {meta}")
            else:
                score = ""
                if r.get("brand_score") is not None:
                    verdict = "pass" if r.get("brand_passed") else "FLAGGED"
                    score = f"  brand {r['brand_score']}/100 {verdict}"
                status = "" if r.get("status") == "ok" else f"  ({r.get('status')})"
                lines.append(
                    f"{clock}    {r['agent']:<11} {r.get('goal', '')}{status}{score}  {meta}"
                )
        elif r["type"] == "reply":
            lines.append(
                f"{clock}  reply     {r['kind']} after {r['steps']} step(s)  |  "
                f"total ${total_cost:.4f}, {total_seconds:.1f}s model time"
            )
    return "\n".join(lines)
