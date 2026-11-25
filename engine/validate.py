"""Check that a brand's knowledge files parse and match brands/_template/knowledge.schema.json."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator


def validate_knowledge(knowledge_dir: Path, schema_file: Path) -> list[str]:
    """Return a list of problems. An empty list means every file is valid."""
    validator = Draft202012Validator(json.loads(schema_file.read_text()))
    problems: list[str] = []
    seen_ids: set[str] = set()
    for path in sorted(knowledge_dir.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text())
        except yaml.YAMLError as exc:
            problems.append(f"{path.name}: not valid YAML: {exc}")
            continue
        for err in validator.iter_errors(data):
            where = "/".join(str(x) for x in err.absolute_path) or "(top)"
            problems.append(f"{path.name} at {where}: {err.message}")
        records = data.get("entries", []) + data.get("usage_rules", []) + data.get("archetypes", [])
        for record in records:
            rid = record.get("id")
            if rid in seen_ids:
                problems.append(f"{path.name}: duplicate id {rid}")
            seen_ids.add(rid)
    return problems
