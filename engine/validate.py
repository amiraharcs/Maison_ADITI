"""Check that a brand's knowledge files parse and match brands/_template/knowledge.schema.json."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator


def knowledge_validator(schema_file: Path) -> Draft202012Validator:
    return Draft202012Validator(json.loads(schema_file.read_text()))


def record_ids(data: dict) -> list[str]:
    records = data.get("entries", []) + data.get("usage_rules", []) + data.get("archetypes", [])
    return [r.get("id") for r in records if isinstance(r, dict)]


def check_file(
    name: str, data: object, validator: Draft202012Validator, seen_ids: set[str]
) -> list[str]:
    """Problems in one parsed file. Ids are added to seen_ids, so duplicates across files
    are caught when files are checked one after another."""
    problems = []
    for err in validator.iter_errors(data):
        where = "/".join(str(x) for x in err.absolute_path) or "(top)"
        problems.append(f"{name} at {where}: {err.message}")
    if not isinstance(data, dict):
        return problems
    for rid in record_ids(data):
        if rid in seen_ids:
            problems.append(f"{name}: duplicate id {rid}")
        seen_ids.add(rid)
    return problems


def validate_knowledge(knowledge_dir: Path, schema_file: Path) -> list[str]:
    """Return a list of problems. An empty list means every file is valid."""
    validator = knowledge_validator(schema_file)
    problems: list[str] = []
    seen_ids: set[str] = set()
    for path in sorted(knowledge_dir.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text())
        except yaml.YAMLError as exc:
            problems.append(f"{path.name}: not valid YAML: {exc}")
            continue
        problems += check_file(path.name, data, validator, seen_ids)
    return problems
