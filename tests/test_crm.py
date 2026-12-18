import json

from engine.agents.agent_zero_loop import AgentZeroLoop
from engine.agents.brand_check import BrandChecker
from engine.agents.crm import NAME_TOKEN, NO_CONSENT, ClientRecord, CRMAgent, load_record
from engine.agents.specialists import get_agents
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.contracts import Task
from engine.llm import FakeProvider
from engine.usage import log_usage

BRAND = load_brand(REPO_ROOT / "brands" / "example-brand")
CLIENTS = BRAND.path / "test-data" / "clients"
GOOD = f"Dear {NAME_TOKEN}, thank you. We hope the candle keeps you company on quiet evenings."


def model_out(channel="email", draft=GOOD, **extra):
    out = {
        "summary": f"{NAME_TOKEN} received a candle.",
        "context": "Reads in the evenings.",
        "next_action": "Send a short after-note.",
        "timing": "In about a week.",
        "channel": channel,
        "draft_message": draft,
        "cautions": [],
    }
    out.update(extra)
    return json.dumps(out)


def fake(first: str, redraft: str = GOOD) -> FakeProvider:
    def reply(system, messages):
        if "<problems>" in messages[-1]["content"]:
            return json.dumps({"draft_message": redraft})
        return first

    return FakeProvider(reply=reply)


def run(record_file: str, provider: FakeProvider):
    record = load_record(CLIENTS / record_file)
    agent = CRMAgent(BRAND, provider, BrandChecker(BRAND), use_llm_check=False)
    task = Task(
        task_id="c",
        agent="crm",
        goal="next step",
        context={"client_record": record, "today": "2026-11-25"},
    )
    return record, agent.run(task)


def test_all_five_fictional_profiles_load():
    records = [load_record(p) for p in sorted(CLIENTS.glob("*.yaml"))]
    assert len(records) == 5
    assert any(not r.consent for r in records)  # the no-consent case
    kinds = {i.kind for r in records for i in r.interactions}
    assert {"delivery", "after_note", "reply", "meeting"} <= kinds


def test_no_consent_means_no_contact_whatever_the_model_says():
    record, result = run("c004-no-consent.yaml", fake(model_out(channel="email")))
    out = result.output
    assert record.consent == []
    assert out["channel"] is None and out["draft_message"] == "" and out["timing"] == ""
    assert out["next_action"] == NO_CONSENT
    assert out["brand_check"] is None  # nothing client-facing to check
    assert "no consent" in " ".join(out["cautions"])  # preferred contact without consent


def test_the_model_is_told_there_is_no_consent():
    p = fake(model_out(channel="none", draft=""))
    run("c004-no-consent.yaml", p)
    assert "none: do not suggest any contact" in p.calls[0][1][-1]["content"]


def test_a_channel_without_consent_is_removed():
    _, result = run("c001-recently-delivered.yaml", fake(model_out(channel="phone")))
    out = result.output
    assert out["channel"] == "email"  # replaced by a consented channel
    assert any("'phone': no consent" in c for c in out["cautions"])


def test_the_name_never_reaches_the_model_and_returns_locally():
    p = fake(model_out())
    record, result = run("c001-recently-delivered.yaml", p)
    sent = p.calls[0][1][-1]["content"]
    assert record.name not in sent and NAME_TOKEN in sent
    assert result.output["draft_message"].startswith(f"Dear {record.name},")


def test_asking_for_a_review_is_revised_then_dropped_if_it_persists():
    asking = f"Dear {NAME_TOKEN}, we would love a review if you have a moment."
    _, fixed = run("c001-recently-delivered.yaml", fake(model_out(draft=asking)))
    assert "review" not in fixed.output["draft_message"]
    assert fixed.output["brand_check"]["passed"]

    p = fake(model_out(draft=asking), redraft=f"Dear {NAME_TOKEN}, please refer a friend.")
    _, dropped = run("c001-recently-delivered.yaml", p)
    assert dropped.output["draft_message"] == "" and dropped.output["channel"] is None
    assert any("asked the client" in c for c in dropped.output["cautions"])
    revision = p.calls[1][1][-1]["content"]
    assert '"review"' in revision and "never do this" in revision  # the exact reason


def test_a_brand_failure_gets_one_revision():
    bad = f"Dear {NAME_TOKEN}, our most iconic candle is yours!"  # V01 block + V02 warn
    p = fake(model_out(draft=bad))
    _, result = run("c003-after-note-replied.yaml", p)
    assert len(p.calls) == 2 and result.output["brand_check"]["passed"]


def test_drafts_are_never_sent():
    _, result = run("c001-recently-delivered.yaml", fake(model_out()))
    assert result.output["sent"] is False and "DRAFT (not sent" in result.output["text"]
    assert not any(hasattr(CRMAgent, m) for m in ("send", "send_message", "email"))


def test_personal_data_stays_out_of_the_usage_log(tmp_path):
    record, result = run("c005-after-note-no-reply.yaml", fake(model_out()))
    log = tmp_path / "usage.jsonl"
    for u in result.usages:
        log_usage(u, "crm", log)
    text = log.read_text()
    for private in (record.name, record.client_id, "asthma", record.notes):
        assert private not in text


def test_missing_record_asks_for_input():
    agent = CRMAgent(BRAND, fake(model_out()), BrandChecker(BRAND), use_llm_check=False)
    result = agent.run(Task(task_id="c", agent="crm", goal="follow up with my collector"))
    assert result.status == "needs_input" and result.open_questions


def test_loop_does_not_brand_check_when_there_is_no_draft():
    class NoDraft:
        def run(self, task):
            from engine.contracts import Result

            return Result(
                task_id=task.task_id,
                agent="crm",
                status="ok",
                output={"text": "summary only", "brand_check": None},
            )

    turns = [("", [("crm_agent", {"goal": "g", "constraints": [], "context": ""})]), ("ok", [])]
    loop = AgentZeroLoop(
        BRAND, FakeProvider(reply=lambda s, m: "", step_reply=lambda m: turns.pop(0))
    )
    loop.agents["crm"] = NoDraft()
    assert loop.handle("x").checks == {}


def test_crm_is_a_real_agent_when_a_model_is_given():
    assert isinstance(get_agents(BRAND, FakeProvider(reply=lambda s, m: ""))["crm"], CRMAgent)


def test_record_schema_rejects_unknown_channels():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ClientRecord(client_id="x", name="y", consent=["carrier pigeon"])
