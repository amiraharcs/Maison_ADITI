import json
import shutil

import pytest
from fastapi.testclient import TestClient

from engine.brand import load_brand
from engine.config import REPO_ROOT
from engine.lessons import store_for
from engine.llm import FakeProvider
from engine.web.app import create_app, session_token

PASSWORD = "quiet-evenings"
SECRET_KEY = "sk-ant-not-a-real-key"


@pytest.fixture
def brand(tmp_path):
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", tmp_path / "b")
    return load_brand(tmp_path / "b")


def model(system, messages):
    """A fake model for every call the page can trigger."""
    if system.startswith("You help"):  # the lesson learner
        return json.dumps(
            {"lesson": "Open with one image.", "applies_when": "captions", "approved_example": ""}
        )
    if system.startswith("You are the brand check"):
        return json.dumps(
            {
                "verdicts": [
                    {"id": v, "passed": True, "reason": "calm"} for v in ("V20", "V21", "V22")
                ],
                "fact_issues": [],
                "suggested_rewrite": "",
            }
        )
    return json.dumps(
        {"drafts": [{"text": "A quiet candle.", "rationale": "r"}], "open_questions": []}
    )


def step(messages):
    # First turn: call the content agent. After its result comes back: reply.
    if any(isinstance(m["content"], list) for m in messages):
        return ("Here is a caption.", [])
    if "caption" in messages[-1]["content"]:
        return ("", [("content_agent", {"goal": "a caption", "constraints": [], "context": ""})])
    return (f"{len(messages)} messages", [])


@pytest.fixture
def client(brand, tmp_path):
    fake = FakeProvider(reply=model, step_reply=step)
    fake.api_key = SECRET_KEY  # as if a provider held a key: it must never reach the browser
    app = create_app(brand, fake, PASSWORD, usage_log=tmp_path / "usage.jsonl")
    client = TestClient(app)
    client.fake = fake  # so tests can look at the prompts the model received
    return client


def signed_in(client):
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 200
    return client


def test_everything_needs_the_password(client):
    for path, body in [
        ("/api/chat", {"message": "hi"}),
        ("/api/brand-check", {"text": "x"}),
        ("/api/feedback", {"original": "a", "correction": "b"}),
    ]:
        assert client.post(path, json=body).status_code == 401
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert client.get("/api/me").json()["signed_in"] is False


def test_login_sets_an_httponly_cookie(client):
    r = client.post("/api/login", json={"password": PASSWORD})
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict")
    assert PASSWORD not in cookie and session_token(PASSWORD) in cookie
    assert client.get("/api/me").json() == {"brand": "Example Brand", "signed_in": True}
    client.post("/api/logout")
    client.cookies.clear()
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401


def test_chat_runs_the_loop_and_returns_brand_scores(client):
    reply = signed_in(client).post("/api/chat", json={"message": "Write a caption"}).json()
    assert reply["kind"] == "route" and reply["text"] == "Here is a caption."
    content = reply["results"][0]
    assert content["agent"] == "content" and content["text"] == "A quiet candle."
    assert content["check"]["passed"] and content["check"]["score"] == 100


def test_chat_history_reaches_the_model(client):
    history = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "reply"}]
    reply = (
        signed_in(client).post("/api/chat", json={"message": "and now?", "history": history}).json()
    )
    assert reply["text"] == "3 messages"  # two earlier turns + the new one


def test_brand_check_endpoint(client):
    r = signed_in(client).post("/api/brand-check", json={"text": "Our most iconic candle!"}).json()
    assert r["passed"] is False and any("hype" in f for f in r["failures"])


def test_this_is_wrong_saves_a_lesson_used_by_the_next_reply(client, brand):
    c = signed_in(client)
    saved = c.post(
        "/api/feedback",
        json={"agent": "content", "original": "A candle.", "correction": "Show the flame."},
    ).json()
    assert saved["id"] == "L001" and saved["lesson"] == "Open with one image."
    assert [x.id for x in store_for(brand.path).all()] == ["L001"]
    c.fake.calls.clear()
    c.post("/api/chat", json={"message": "Write a caption"})
    # the content agent's prompt for that very next reply carries the new lesson
    content_prompts = [system for system, _ in c.fake.calls if "content agent" in system]
    assert content_prompts and "[L001] Open with one image." in content_prompts[0]


def test_unknown_agent_is_rejected(client):
    r = signed_in(client).post(
        "/api/feedback", json={"agent": "nobody", "original": "a", "correction": "b"}
    )
    assert r.status_code == 422


def test_no_secrets_in_the_page_or_the_responses(client):
    page = client.get("/").text
    assert "<title>Agent Zero</title>" in page and "fetch(" in page
    for secret in (SECRET_KEY, PASSWORD, "sk-ant"):
        assert secret not in page
    c = signed_in(client)
    for r in (
        c.get("/api/me"),
        c.post("/api/chat", json={"message": "Write a caption"}),
        c.post("/api/brand-check", json={"text": "A candle."}),
    ):
        assert SECRET_KEY not in r.text


def test_page_inserts_model_text_safely(client):
    page = client.get("/").text
    assert "innerHTML" not in page  # model output is only ever set with textContent


def test_the_app_refuses_to_start_without_a_password(brand):
    with pytest.raises(ValueError, match="WEB_PASSWORD"):
        create_app(brand, FakeProvider(reply=model), "")


def test_usage_is_logged_with_numbers_only(client, tmp_path):
    signed_in(client).post("/api/chat", json={"message": "Write a caption"})
    log = (tmp_path / "usage.jsonl").read_text()
    assert '"agent": "content"' in log and "A quiet candle" not in log
