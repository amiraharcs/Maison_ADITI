import json
import shutil

import pytest

from engine.agents.competitor import NOTHING_FOUND, CompetitorAgent
from engine.agents.specialists import get_agents
from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.contracts import Task
from engine.llm import FakeProvider, Source

URL_A, URL_B = "https://house.example/about", "https://press.example/feature"
OUR_ID = "positioning.one-line"  # one of the example brand's knowledge entries


@pytest.fixture
def brand(tmp_path):
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    return load_brand(tmp_path / "b")


def finding(claim, *urls):
    return {"claim": claim, "source_urls": list(urls)}


def insight(point, ids=(OUR_ID,), urls=(URL_A,)):
    return {"point": point, "knowledge_ids": list(ids), "source_urls": list(urls)}


def report(**overrides):
    out = {
        "subject": "Lumen House",
        "positioning": [finding("Sells candles in department stores.", URL_A)],
        "messaging": [finding("Talks about cosy evenings.", URL_B)],
        "digital_activity": [finding("Posts daily on Instagram.", URL_A, URL_B)],
        "content_patterns": [],
        "audience_approach": [finding("Runs seasonal discounts.", URL_A)],
        "opportunities": [insight("Their volume leaves room for slow, small batches.")],
        "implications": [insight("Keep the quiet-evening image; avoid daily posting.")],
        "found_reliable_information": True,
    }
    out.update(overrides)
    return json.dumps(out)


SOURCES = (Source(URL_A, "About"), Source(URL_B, "Feature"))


def provider(structured=None, sources=SOURCES):
    return FakeProvider(
        reply=lambda s, m: structured or report(),
        search_reply=lambda prompt: (
            "They sell widely [1]. Press notes cosy themes [2].",
            list(sources),
        ),
    )


def run(brand, p, **kw):
    return CompetitorAgent(brand, p, **kw).run(
        Task(task_id="k", agent="competitor", goal="Lumen House")
    )


def test_two_steps_and_every_section_is_sourced(brand):
    p = provider()
    out = run(brand, p).output
    assert len(p.calls) == 2  # search, then structure
    assert "slow-poured candles" not in p.calls[0][0]  # our knowledge stays out of searches
    assert "slow-poured candles" in p.calls[1][0]  # but it is there to compare against
    assert out["found_reliable_information"]
    for section in ("positioning", "messaging", "digital_activity", "audience_approach"):
        assert all(f["source_urls"] for f in out[section])


def test_unretrieved_sources_are_set_aside(brand):
    structured = report(messaging=[finding("Invented claim.", "https://nowhere.example")])
    out = run(brand, provider(structured)).output
    assert out["messaging"] == [] and out["unverified"] == ["Invented claim."]


def test_implications_must_be_tied_to_our_knowledge(brand):
    structured = report(
        implications=[
            insight("Specific to us."),
            insight("Post more often.", ids=()),  # names no entry: generic advice
            insight("Made-up link.", ids=("positioning.does-not-exist",)),
        ]
    )
    out = run(brand, provider(structured)).output
    assert [i["point"] for i in out["implications"]] == ["Specific to us."]
    assert out["generic"] == ["Post more often.", "Made-up link."]
    assert "Generic (not tied to our knowledge): Post more often." in out["text"]


def test_report_is_saved_as_markdown_for_reuse(brand):
    out = run(brand, provider()).output
    path = brand.path / "reports" / "competitors"
    files = list(path.glob("*-lumen-house.md"))
    assert len(files) == 1 and out["report_path"] == str(files[0])
    md = files[0].read_text()
    assert md.startswith("# Competitor report: Lumen House")
    assert "## Implications for us" in md and f"(ours: {OUR_ID})" in md
    assert "## Sources" in md and URL_A in md and "[1]" in md


def test_save_can_be_turned_off(brand):
    out = run(brand, provider(), save_reports=False).output
    assert out["report_path"] is None and not (brand.path / "reports").exists()


def test_nothing_found_is_honest_and_costs_one_call(brand):
    p = FakeProvider(reply=lambda s, m: "unused")  # default search finds nothing
    result = run(brand, p)
    assert len(p.calls) == 1
    assert (
        not result.output["found_reliable_information"] and NOTHING_FOUND in result.output["text"]
    )


def test_competitor_is_a_real_agent_when_a_model_is_given(brand):
    agents = get_agents(brand, FakeProvider(reply=lambda s, m: ""))
    assert isinstance(agents["competitor"], CompetitorAgent)


def test_entry_ids_are_read_from_the_knowledge_slice(brand):
    assert OUR_ID in brand.entry_ids(["positioning"])
    assert brand.entry_ids(["positioning"]).isdisjoint(brand.entry_ids(["audience"]))
    assert brand.entry_ids(["archetypes"]) == set()  # an area this brand doesn't have
