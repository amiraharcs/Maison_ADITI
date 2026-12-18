"""Client record storage, behind a small interface so another CRM can plug in later.

PROVISIONAL: the record format (engine/agents/crm.py ClientRecord) and where real records
live both wait for the owner's answers. Until then only fictional test records exist.

Why a Protocol: the panel API and the CRM agent only ever call list / get / save. Anything
that has those three methods is a ClientStore (structural typing: no base class needed),
so a store backed by another CRM's API can replace YamlClientStore without any change to
the routes or the agent.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

import yaml

from engine.agents.crm import RECORD_DIRS, ClientRecord


class ClientStore(Protocol):
    def list(self) -> list[ClientRecord]: ...

    def get(self, client_id: str) -> ClientRecord | None: ...

    def save(self, record: ClientRecord) -> None: ...


class YamlClientStore:
    """One YAML file per client, in brands/<id>/clients/ then brands/<id>/test-data/clients/
    (the same folders, in the same order, as the CRM agent's find_record)."""

    def __init__(self, brand_path: Path):
        self.brand_path = brand_path

    def _files(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for folder in RECORD_DIRS:
            for path in sorted((self.brand_path / folder).glob("*.yaml")):
                data = yaml.safe_load(path.read_text()) or {}
                cid = data.get("client_id")
                if cid and cid not in found:  # the first folder wins, as in find_record
                    found[cid] = path
        return found

    def list(self) -> list[ClientRecord]:
        return [ClientRecord(**yaml.safe_load(p.read_text())) for p in self._files().values()]

    def get(self, client_id: str) -> ClientRecord | None:
        path = self._files().get(client_id)
        return ClientRecord(**yaml.safe_load(path.read_text())) if path else None

    def save(self, record: ClientRecord) -> None:
        """Overwrite the record's own file, or create clients/<id>.yaml for a new client."""
        path = self._files().get(record.client_id)
        if path is None:
            path = self.brand_path / RECORD_DIRS[0] / f"{record.client_id.lower()}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
        data = record.model_dump(mode="json")
        path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
