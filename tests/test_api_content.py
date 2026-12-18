"""Part 3: knowledge, reports and clients endpoints (fake provider, temporary brand folder)."""

import json
from datetime import date

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from engine.agents.crm import ClientRecord, Interaction
from engine.api.routes import PAID_ONLY, build_router
from engine.clients import YamlClientStore
from engine.costs import read_rows
from engine.llm import FakeProvider

B = {"brand": "example-brand"}


def model(system, messages):
    if system.startswith("You are the research agent"):  # drafting a knowledge entry
        return json.dumps(
            {
                "area": "audience",
                "slug": "Window Seat Readers",
                "title": "Readers by the window",
                "visibility": "internal",
                "content": "Many clients read in the evening.",
                "sources": ["Owner's notes, first line"],
            }
        )
    if system.startswith("You are the relationship agent"):
        return json.dumps(
            {
                "summary": "[CLIENT] received one candle in November.",
                "context": "Reads in the evenings.",
                "next_action": "Send a short note.",
                "timing": "in about two weeks",
                "channel": "email",
                "draft_message": "Dear [CLIENT], I hope the candle has found its corner.",
                "cautions": [],
            }
        )
    if system.startswith("You are the brand check"):
        verdicts = [{"id": v, "passed": True, "reason": "calm"} for v in ("V20", "V21", "V22")]
        return json.dumps({"verdicts": verdicts, "fact_issues": [], "suggested_rewrite": ""})
    raise AssertionError(f"unexpected call: {system[:60]}")


@pytest.fixture
def client(make_client):
    return make_client(FakeProvider(reply=model))


def knowledge_dir(client, brand="example-brand"):
    return client.settings.brands_dir / brand / "knowledge"


# --- knowledge ---
def test_knowledge_list_validates_every_file(client):
    files = client.get("/api/knowledge", params=B).json()
    assert [f["file"] for f in files] == [
        "audience.yaml",
        "collection.yaml",
        "philosophy.yaml",
        "positioning.yaml",
    ]
    assert all(f["valid"] and f["error"] is None and f["entries"] > 0 for f in files)
    assert files[3]["title"] == "Positioning"


def test_an_invalid_file_is_reported_not_hidden(client):
    path = knowledge_dir(client) / "audience.yaml"
    path.write_text(path.read_text().replace("version:", "versione:"))
    audience = client.get("/api/knowledge", params=B).json()[0]
    assert audience["valid"] is False and "version" in audience["error"]


def test_read_one_file(client):
    data = client.get("/api/knowledge/positioning.yaml", params=B).json()
    assert data["area"] == "positioning" and data["entries"][0]["id"] == "positioning.one-line"
    assert client.get("/api/knowledge/missing.yaml", params=B).status_code == 404


@pytest.mark.parametrize("name", ["Positioning.yaml", "positioning.yml", ".hidden.yaml", "a..yaml"])
def test_only_plain_file_names(client, name):
    assert client.get(f"/api/knowledge/{name}", params=B).status_code == 400
    assert client.put(f"/api/knowledge/{name}", params=B, json={}).status_code == 400


def test_no_path_tricks(client):
    for name in ("..%2Fbrand.yaml", "%2E%2E%2Fbrand.yaml"):
        r = client.get(f"/api/knowledge/{name}", params=B)
        assert r.status_code in (400, 404)
        assert "display_name" not in r.text  # brand.yaml was never read


def test_put_refuses_an_invalid_file_and_writes_nothing(client):
    path = knowledge_dir(client) / "positioning.yaml"
    before = path.read_bytes()
    data = yaml.safe_load(before)
    del data["version"]
    r = client.put("/api/knowledge/positioning.yaml", params=B, json=data)
    assert r.status_code == 422
    assert any("version" in e for e in r.json()["detail"]["errors"])
    assert path.read_bytes() == before


def test_put_refuses_an_id_used_in_another_file(client):
    data = yaml.safe_load((knowledge_dir(client) / "positioning.yaml").read_text())
    other = yaml.safe_load((knowledge_dir(client) / "audience.yaml").read_text())
    data["entries"].append({**data["entries"][0], "id": other["entries"][0]["id"]})
    r = client.put("/api/knowledge/positioning.yaml", params=B, json=data)
    assert r.status_code == 422 and "duplicate id" in r.json()["detail"]["errors"][0]


def test_put_saves_a_valid_file_in_key_order(client):
    data = client.get("/api/knowledge/positioning.yaml", params=B).json()
    data["entries"][0]["title"] = "Positioning, in one line"
    assert client.put("/api/knowledge/positioning.yaml", params=B, json=data).status_code == 200
    text = (knowledge_dir(client) / "positioning.yaml").read_text()
    assert list(yaml.safe_load(text)) == ["area", "brand", "source_document", "version", "entries"]
    assert client.get("/api/knowledge/positioning.yaml", params=B).json() == data


def test_draft_proposes_an_entry_and_saves_nothing(client):
    before = {p.name: p.read_bytes() for p in knowledge_dir(client).iterdir()}
    r = client.post("/api/knowledge/draft", json={**B, "text": "Many clients read at night."})
    assert r.status_code == 200
    out = r.json()
    assert out["file"] == "audience.yaml" and out["saved"] is False
    assert out["entry"]["id"] == "audience.window-seat-readers"  # the id is built in code
    assert out["valid"] is True and out["errors"] == []
    assert {p.name: p.read_bytes() for p in knowledge_dir(client).iterdir()} == before
    assert [r["agent"] for r in read_rows(client.settings.usage_log)] == ["research"]


def test_draft_on_a_free_tier_needs_a_demo_brand(make_client):
    fake = FakeProvider(reply=model)
    client = make_client(fake, provider="gemini")
    r = client.post("/api/knowledge/draft", json={"brand": "private-house", "text": "notes"})
    assert r.status_code == 403 and r.json()["detail"] == PAID_ONLY and fake.calls == []


# --- reports ---
REPORT = """# Competitor report: House X

_Generated 2026-12-01. Verify before use._

## Positioning

- Quiet and slow. [1]

## Implications for us

- Keep the cure time visible. [1] (ours: positioning.studio)

## Sources

1. https://example.org
"""


def add_report(client, name="2026-12-01-house-x"):
    folder = client.settings.brands_dir / "example-brand" / "reports" / "competitors"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(REPORT)


def test_no_reports_yet(client):
    assert client.get("/api/reports", params=B).json() == []


def test_reports_list_detail_and_review(client):
    add_report(client)
    listed = client.get("/api/reports", params=B).json()
    assert listed == [
        {
            "id": "2026-12-01-house-x",
            "title": "Competitor report: House X",
            "agent": "competitor",
            "status": "new",
            "created": "2026-12-01",
            "cost_usd": None,  # not recorded per report: no made-up number
        }
    ]
    report = client.get("/api/reports/2026-12-01-house-x", params=B).json()
    assert report["summary"] == "Generated 2026-12-01. Verify before use."
    assert report["recommendations"] == [
        "Keep the cure time visible. [1] (ours: positioning.studio)"
    ]
    assert report["sections"][0] == {"title": "Positioning", "items": ["Quiet and slow. [1]"]}

    r = client.patch("/api/reports/2026-12-01-house-x", params=B, json={"status": "reviewed"})
    assert r.status_code == 200 and r.json()["status"] == "reviewed"
    assert client.get("/api/reports", params=B).json()[0]["status"] == "reviewed"
    md = client.settings.brands_dir / "example-brand/reports/competitors/2026-12-01-house-x.md"
    assert md.read_text() == REPORT  # the agent's Markdown is never rewritten


def test_report_errors(client):
    add_report(client)
    assert client.get("/api/reports/nope", params=B).status_code == 404
    bad = client.patch("/api/reports/2026-12-01-house-x", params=B, json={"status": "done"})
    assert bad.status_code == 422


# --- clients ---
def test_clients_list_with_last_interaction(client):
    clients = client.get("/api/clients", params=B).json()
    assert [c["client_id"] for c in clients] == ["C001", "C002", "C003", "C004", "C005"]
    assert clients[0]["name"] == "Nadia Whitlow" and clients[0]["last_interaction"] == "2026-11-18"
    one = client.get("/api/clients/C001", params=B).json()
    assert one == clients[0]
    assert client.get("/api/clients/C999", params=B).status_code == 404
    assert client.get("/api/clients/..%2Fx", params=B).status_code == 404


def test_suggest_drafts_but_never_sends(client):
    r = client.post("/api/clients/C001/suggest", params=B, json={"today": "2026-12-02"})
    assert r.status_code == 200
    out = r.json()
    assert out["sent"] is False and out["channel"] == "email"
    assert out["draft_message"].startswith("Dear Nadia Whitlow")  # the name returns locally
    assert isinstance(out["brand_score"], int) and isinstance(out["brand_passed"], bool)
    log = client.settings.usage_log.read_text()
    assert "Nadia" not in log and "C001" not in log  # only token counts reach the log
    assert {r["agent"] for r in read_rows(client.settings.usage_log)} == {"crm"}


def test_suggest_without_consent_has_no_draft(client):
    out = client.post("/api/clients/C004/suggest", params=B).json()
    assert out["draft_message"] == "" and out["channel"] == "none"
    assert out["brand_score"] is None and out["brand_passed"] is None


def test_suggest_on_a_free_tier_needs_a_demo_brand(make_client):
    fake = FakeProvider(reply=model)
    client = make_client(fake, provider="gemini")
    r = client.post("/api/clients/C001/suggest", params={"brand": "private-house"})
    assert r.status_code == 403 and fake.calls == []


def test_yaml_store_saves_and_reads_back(brands_dir):
    store = YamlClientStore(brands_dir / "example-brand")
    record = store.get("C001")
    record.notes = "Prefers handwritten notes."
    store.save(record)
    assert store.get("C001").notes == "Prefers handwritten notes."
    new = ClientRecord(
        client_id="C900",
        name="Test Person",
        interactions=[Interaction(date=date(2026, 12, 1), kind="enquiry")],
    )
    store.save(new)
    assert (brands_dir / "example-brand" / "clients" / "c900.yaml").exists()
    assert store.get("C900") == new and len(store.list()) == 6


def test_another_client_store_plugs_in(make_settings):
    class MemoryStore:  # no base class: having list/get/save is enough (a Protocol)
        def __init__(self, _brand_path):
            self.records = {"M1": ClientRecord(client_id="M1", name="Memory Person")}

        def list(self):
            return list(self.records.values())

        def get(self, client_id):
            return self.records.get(client_id)

        def save(self, record):
            self.records[record.client_id] = record

    app = FastAPI()
    app.include_router(
        build_router(make_settings(), FakeProvider(reply=model), client_store=MemoryStore)
    )
    clients = TestClient(app).get("/api/clients", params=B).json()
    assert [c["client_id"] for c in clients] == ["M1"] and clients[0]["last_interaction"] is None
