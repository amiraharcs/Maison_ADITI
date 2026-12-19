"""API keys (engine/secrets.py, /api/settings/keys): Keychain first, env as fallback, checked
before saving, never shown. The keyring is in memory (conftest) and HTTP is mocked: no
test touches the real Keychain or the network."""

import json
import logging

import httpx2
import pytest
from keyring.backends import fail, null

from engine.llm import AnthropicProvider, GeminiProvider
from engine.secrets import SERVICE, KeyStore, KeyStoreError, mask

GOOD = "sk-ant-api03-" + "x" * 80 + "GOOD"
BAD = "sk-ant-api03-" + "y" * 80 + "BADD"
ADMIN = "sk-ant-admin01-" + "z" * 80 + "ADMN"
GEMINI = "AIza" + "g" * 35


def mock_http(accept: set[str], seen: list | None = None) -> httpx2.Client:
    """A pretend internet: a key in `accept` gets 200, anything else 401."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        sent = request.headers.get("x-api-key") or request.headers.get("x-goog-api-key")
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        if (sent or bearer) not in accept:
            return httpx2.Response(401, json={"error": {"type": "authentication_error"}})
        if request.url.path == "/v1/models":
            return httpx2.Response(
                200, json={"data": [], "has_more": False, "first_id": None, "last_id": None}
            )
        return httpx2.Response(200, json={"data": [], "has_more": False, "models": []})

    return httpx2.Client(transport=httpx2.MockTransport(handle))


def test_mask_shows_only_the_kind_and_last_four():
    assert mask(GOOD) == "sk-ant-api03-…GOOD"
    assert mask(ADMIN) == "sk-ant-admin01-…ADMN"
    assert mask(GEMINI) == "AIza…gggg"
    assert mask("short-key") == "…"


def test_keychain_first_then_env(make_settings, memory_keyring):
    store = KeyStore(make_settings(anthropic_api_key="sk-ant-from-env-" + "e" * 20))
    assert store.source("anthropic") == "env"
    assert store.get("anthropic").startswith("sk-ant-from-env")
    memory_keyring.set_password(SERVICE, "anthropic", GOOD)
    assert store.source("anthropic") == "keychain" and store.get("anthropic") == GOOD
    store.delete("anthropic")
    assert store.source("anthropic") == "env"  # .env can't be deleted from the panel
    assert store.get("gemini") is None and store.status("gemini").is_set is False


def test_empty_env_key_counts_as_unset(make_settings):
    assert KeyStore(make_settings(google_api_key="")).get("gemini") is None


@pytest.mark.parametrize("backend", [fail.Keyring(), null.Keyring()])
def test_no_keychain_falls_back_cleanly(make_settings, backend):
    """A container has no Keychain: reads fall back to env, writes say so clearly."""
    store = KeyStore(make_settings(google_api_key=GEMINI), backend=backend)
    assert store.get("gemini") == GEMINI and store.source("gemini") == "env"
    with pytest.raises(KeyStoreError, match="GOOGLE_API_KEY"):
        store.set("gemini", GEMINI)
    store.delete("gemini")  # nothing to delete: no error


def test_providers_read_their_key_through_the_keystore(make_settings, memory_keyring):
    memory_keyring.set_password(SERVICE, "anthropic", GOOD)
    memory_keyring.set_password(SERVICE, "gemini", GEMINI)
    settings = make_settings(anthropic_api_key=None, google_api_key=None)
    assert AnthropicProvider(settings).client.api_key == GOOD
    assert GeminiProvider(settings).http.headers["x-goog-api-key"] == GEMINI
    memory_keyring.items.clear()
    with pytest.raises(RuntimeError, match="API & billing"):
        AnthropicProvider(settings)


def test_a_working_key_is_saved_and_never_shown(make_client, memory_keyring, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    client = make_client(http=mock_http({GOOD}))
    r = client.post("/api/settings/keys", json={"provider": "anthropic", "key": GOOD})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["is_set"] and body["source"] == "keychain" and body["last_check_ok"]
    assert body["masked"] == "sk-ant-api03-…GOOD" and body["added_at"]
    assert memory_keyring.get_password(SERVICE, "anthropic") == GOOD
    listing = client.get("/api/settings/keys")
    assert [k["provider"] for k in listing.json()] == ["anthropic", "anthropic_admin", "gemini"]
    removed = client.delete("/api/settings/keys/anthropic")
    assert removed.status_code == 200 and removed.json()["is_set"] is False
    # Nowhere: not in a response, a log line, or the settings file.
    for text in (r.text, listing.text, removed.text, caplog.text):
        assert GOOD not in text and "x" * 40 not in text
    assert GOOD not in (tmp_path / "data" / "settings.json").read_text()


def test_a_bad_key_is_not_saved(make_client, memory_keyring, caplog):
    caplog.set_level(logging.DEBUG)
    client = make_client(http=mock_http({GOOD}))
    r = client.post("/api/settings/keys", json={"provider": "anthropic", "key": BAD})
    assert r.status_code == 400 and "Not saved" in r.json()["detail"]
    assert memory_keyring.items == {}
    assert BAD not in r.text and BAD not in caplog.text


def test_obvious_mistakes_are_caught_without_a_network_call(make_client):
    seen: list = []
    client = make_client(http=mock_http({GOOD}, seen))
    for provider, key in [("anthropic", ADMIN), ("anthropic_admin", GOOD), ("anthropic", "a b")]:
        r = client.post("/api/settings/keys", json={"provider": provider, "key": key})
        assert r.status_code == 400
    assert seen == []


@pytest.mark.parametrize(
    ("provider", "key", "path"),
    [
        ("anthropic_admin", ADMIN, "/v1/organizations/cost_report"),
        ("gemini", GEMINI, "/v1beta/models"),
    ],
)
def test_each_provider_is_checked_with_its_free_call(make_client, provider, key, path):
    seen: list = []
    client = make_client(http=mock_http({key}, seen))
    r = client.post("/api/settings/keys", json={"provider": provider, "key": key})
    assert r.status_code == 200 and r.json()["is_set"]
    assert [req.url.path for req in seen] == [path]


def test_malformed_requests_never_echo_the_key(make_client):
    client = make_client(http=mock_http(set()))
    for body in ({"provider": "nope", "key": GOOD}, {"provider": 1, "key": GOOD}, [GOOD]):
        r = client.post("/api/settings/keys", content=json.dumps(body))
        assert r.status_code in (404, 422) and GOOD not in r.text
    assert client.delete("/api/settings/keys/nope").status_code == 404


def test_no_keychain_on_the_server_is_a_clear_409(make_client, memory_keyring, monkeypatch):
    import keyring

    keyring.set_keyring(fail.Keyring())
    client = make_client(http=mock_http({GEMINI}))
    r = client.post("/api/settings/keys", json={"provider": "gemini", "key": GEMINI})
    assert r.status_code == 409 and "environment variable" in r.json()["detail"]


def test_demo_mode_blocks_key_writes_and_hides_details(make_client, memory_keyring):
    memory_keyring.set_password(SERVICE, "gemini", GEMINI)
    client = make_client(provider="fake", demo_only=True, http=mock_http({GOOD}))
    for r in (
        client.post("/api/settings/keys", json={"provider": "anthropic", "key": GOOD}),
        client.delete("/api/settings/keys/gemini"),
    ):
        assert (
            r.status_code == 403 and r.json()["detail"] == "Keys can't be changed on the demo link"
        )
    listing = client.get("/api/settings/keys").json()
    gemini = next(k for k in listing if k["provider"] == "gemini")
    assert gemini == {
        "provider": "gemini",
        "is_set": True,
        "masked": None,
        "source": None,
        "added_at": None,
        "last_check_ok": None,
    }
    assert memory_keyring.get_password(SERVICE, "gemini") == GEMINI  # still there
