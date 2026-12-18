"""Shared fixtures for the control panel API tests (test_api_*.py, test_demo_only.py).

A temporary brands folder holds a copy of the example brand (a demo brand), a made-up
non-demo brand ("private-house", a copy with another name) and the template. Logs go to a
temporary folder, and settings never read the real .env.
"""

import shutil

import pytest
import yaml
from fastapi.testclient import TestClient

from engine.brand import load_brand
from engine.config import REPO_ROOT, Settings
from engine.llm import FakeProvider
from engine.web.app import create_app

PRIVATE = "private-house"


@pytest.fixture
def brands_dir(tmp_path):
    root = tmp_path / "brands"
    shutil.copytree(REPO_ROOT / "brands" / "_template", root / "_template")
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", root / "example-brand")
    private = root / PRIVATE
    shutil.copytree(REPO_ROOT / "brands" / "example-brand", private)
    config = yaml.safe_load((private / "brand.yaml").read_text())
    config.update(id=PRIVATE, display_name="Private House")
    (private / "brand.yaml").write_text(yaml.safe_dump(config))
    return root


@pytest.fixture
def make_settings(brands_dir, tmp_path):
    def make(**overrides) -> Settings:
        values = {
            "brand": "example-brand",
            "brands_dir": brands_dir,
            "usage_log": tmp_path / "logs" / "usage.jsonl",
            "runs_dir": tmp_path / "logs" / "runs",
            "provider": "anthropic",
            "web_password": "test-password",
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)

    return make


@pytest.fixture
def make_client(make_settings):
    """make_client(llm=None, **settings) -> a TestClient on the full web app.
    llm is the provider object; provider= (a setting) names the configured back end."""

    def make(llm=None, **overrides) -> TestClient:
        settings = make_settings(**overrides)
        provider = llm or FakeProvider(reply=lambda _s, _m: "fake answer")
        brand = load_brand(settings.brand_dir)
        app = create_app(
            brand,
            provider,
            settings.web_password.get_secret_value(),
            settings.usage_log,
            settings.runs_dir,
            settings=settings,
        )
        client = TestClient(app)
        client.settings = settings
        client.provider = provider
        return client

    return make
