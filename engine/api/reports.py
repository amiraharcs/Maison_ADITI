"""Saved reports (brands/<id>/reports/, git-ignored) for the panel.

A report is any Markdown file under reports/, today the competitor agent's reports in
reports/competitors/. Its id is the file name without .md, its agent the folder it sits in.
Review status lives in a small sidecar file, reports/status.yaml ({id: reviewed}), so the
agents' Markdown is never rewritten by the panel.

Cost per report is not stored anywhere yet, so cost_usd is None (no made-up numbers).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import yaml
from fastapi import HTTPException

REPORT_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
STATUS_FILE = "status.yaml"
RECOMMEND = re.compile(r"(?i)implication|recommend|opportunit|next step")


def _dir(brand_path: Path) -> Path:
    return brand_path / "reports"


def _files(brand_path: Path) -> dict[str, Path]:
    root = _dir(brand_path)
    if not root.exists():
        return {}
    return {p.stem: p for p in sorted(root.rglob("*.md")) if REPORT_ID.match(p.stem)}


def _statuses(brand_path: Path) -> dict[str, str]:
    path = _dir(brand_path) / STATUS_FILE
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}


def _meta(brand_path: Path, rid: str, path: Path, statuses: dict) -> dict:
    text = path.read_text()
    title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), rid)
    folder = path.parent.name
    day = re.match(r"\d{4}-\d{2}-\d{2}", rid)
    created = day.group(0) if day else datetime.fromtimestamp(path.stat().st_mtime, UTC).date()
    return {
        "id": rid,
        "title": title,
        # reports/competitors/x.md -> competitor
        "agent": folder.removesuffix("s") if folder != "reports" else "agent_zero",
        "status": statuses.get(rid, "new"),
        "created": str(created),
        "cost_usd": None,
    }


def listing(brand_path: Path) -> list[dict]:
    statuses = _statuses(brand_path)
    items = [_meta(brand_path, rid, p, statuses) for rid, p in _files(brand_path).items()]
    return sorted(items, key=lambda r: r["created"], reverse=True)


def _path(brand_path: Path, rid: str) -> Path:
    path = _files(brand_path).get(rid) if REPORT_ID.match(rid) else None
    if path is None:
        raise HTTPException(status_code=404, detail=f"No report {rid!r}.")
    return path


def sections(markdown: str) -> list[dict]:
    """## headings with their bullet points (and plain lines)."""
    out: list[dict] = []
    for line in markdown.splitlines():
        if line.startswith("## "):
            out.append({"title": line[3:].strip(), "items": []})
        elif out and line.strip():
            out[-1]["items"].append(line.strip().removeprefix("- "))
    return out


def detail(brand_path: Path, rid: str) -> dict:
    path = _path(brand_path, rid)
    markdown = path.read_text()
    parts = sections(markdown)
    # The summary: the first plain paragraph before any section.
    intro = markdown.split("\n## ", 1)[0].splitlines()
    summary = " ".join(
        ln.strip().strip("_") for ln in intro if ln.strip() and not ln.startswith("#")
    )
    recommendations = [
        item
        for s in parts
        if RECOMMEND.search(s["title"])
        for item in s["items"]
        if item != "(none)"
    ]
    return {
        **_meta(brand_path, rid, path, _statuses(brand_path)),
        "summary": summary,
        "recommendations": recommendations,
        "sections": parts,
        "markdown": markdown,
    }


def set_status(brand_path: Path, rid: str, status: str) -> dict:
    _path(brand_path, rid)  # 404 for an unknown report
    statuses = _statuses(brand_path)
    statuses[rid] = status
    (_dir(brand_path) / STATUS_FILE).write_text(yaml.safe_dump(statuses, sort_keys=True))
    return detail(brand_path, rid)
