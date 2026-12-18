"""Brand knowledge for the panel: list, read, validate-then-write, and draft from notes.

Safety rules, all enforced here so no route can forget them:
- File names must match ^[a-z0-9-]+\\.yaml$: no slashes, no "..", no hidden files, so a
  request can only ever touch a file directly inside brands/<id>/knowledge/.
- A write is validated first (the JSON schema, plus duplicate ids against the brand's
  other files). On any problem nothing is written.
- A draft is only a proposal: it is returned, never saved. The owner reviews it and then
  saves it with PUT. (People approve; agents propose.)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, Field

from engine.validate import check_file, knowledge_validator, record_ids, validate_knowledge

FILE_NAME = re.compile(r"^[a-z0-9-]+\.yaml$")


def schema_file(brands_dir: Path) -> Path:
    return brands_dir / "_template" / "knowledge.schema.json"


def knowledge_path(brand_path: Path, file: str) -> Path:
    if not FILE_NAME.match(file):
        raise HTTPException(
            status_code=400,
            detail="A knowledge file name is lower-case letters, digits and dashes, "
            "ending in .yaml (for example audience.yaml).",
        )
    return brand_path / "knowledge" / file


def summaries(brand_path: Path, brands_dir: Path) -> list[dict]:
    problems = validate_knowledge(brand_path / "knowledge", schema_file(brands_dir))
    out = []
    for path in sorted((brand_path / "knowledge").glob("*.yaml")):
        mine = [p for p in problems if p.startswith(path.name)]
        try:
            data = yaml.safe_load(path.read_text()) or {}
        except yaml.YAMLError:
            data = {}
        title = str(data.get("area", path.stem)).replace("-", " ").replace("_", " ")
        out.append(
            {
                "file": path.name,
                "title": title.capitalize(),
                "entries": len(record_ids(data)) if isinstance(data, dict) else 0,
                "valid": not mine,
                "error": "; ".join(mine) or None,
            }
        )
    return out


def read(brand_path: Path, file: str) -> dict:
    path = knowledge_path(brand_path, file)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"No knowledge file {file!r}.")
    return yaml.safe_load(path.read_text()) or {}


def problems_for(brand_path: Path, brands_dir: Path, file: str, data: Any) -> list[str]:
    """What would be wrong if `data` were saved as `file`, next to the other files."""
    seen: set[str] = set()
    for other in sorted((brand_path / "knowledge").glob("*.yaml")):
        if other.name != file:
            try:
                seen.update(record_ids(yaml.safe_load(other.read_text()) or {}))
            except yaml.YAMLError:
                pass  # that file's own problem, reported by GET /api/knowledge
    return check_file(file, data, knowledge_validator(schema_file(brands_dir)), seen)


def write(brand_path: Path, brands_dir: Path, file: str, data: Any) -> None:
    path = knowledge_path(brand_path, file)
    problems = problems_for(brand_path, brands_dir, file, data)
    if problems:
        raise HTTPException(
            status_code=422,
            detail={"message": "Not saved: the file has problems.", "errors": problems},
        )
    # sort_keys=False keeps the key order the owner sees; allow_unicode keeps accents.
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100))


# --- drafting an entry from pasted notes ---
DraftArea = Literal["positioning", "philosophy", "collection", "audience"]


class EntryDraft(BaseModel):
    """What the model returns. The id and file are built in code, not trusted to the model."""

    area: DraftArea = Field(description="Which knowledge file this belongs in")
    slug: str = Field(description="Short id after the dot, lower-case words joined by dashes")
    title: str
    visibility: Literal["public", "internal"] = Field(
        description="public only if the wording may appear in client-facing text"
    )
    content: str = Field(description="The fact, in plain words, using only the notes")
    sources: list[str] = Field(description="Where in the notes it came from; at least one")


def draft_prompt(notes: str) -> str:
    from engine.prompts import load_template

    return load_template("knowledge_draft").format(notes=notes)


def to_entry(draft: EntryDraft) -> dict:
    slug = re.sub(r"[^a-z0-9]+", "-", draft.slug.lower()).strip("-") or "new-entry"
    return {
        "id": f"{draft.area}.{slug}",
        "title": draft.title,
        "visibility": draft.visibility,
        "content": draft.content,
        "sources": draft.sources or ["Owner's notes (pasted in the panel)"],
    }


def check_draft(brand_path: Path, brands_dir: Path, file: str, entry: dict) -> list[str]:
    """Would the file still be valid with this entry added? Nothing is written."""
    path = brand_path / "knowledge" / file
    data = (yaml.safe_load(path.read_text()) if path.exists() else None) or {}
    proposed = {**data, "entries": [*data.get("entries", []), entry]}
    return problems_for(brand_path, brands_dir, file, proposed)
