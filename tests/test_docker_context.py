"""The Docker image must never be able to contain private brand data or secrets.

1. .dockerignore is parsed with Docker's own rules, and every private path must be excluded
   from the build context (so no Dockerfile line could copy it, even by mistake).
2. Opt-in (`uv run pytest -m docker`, needs Docker and network): the image is built and
   /app/brands must hold exactly _template and example-brand.

Private brand names are not written here (the repo is public): the test reads the real
brands/ folder, so on the owner's machine every private brand present is checked, and a
made-up name stands in for them everywhere (CI has none).
"""

import re
import shutil
import subprocess

import pytest

from engine.config import REPO_ROOT

PUBLIC_BRANDS = {"_template", "example-brand"}
IMAGE = "agent-demo-test"


def rules() -> list[tuple[bool, re.Pattern]]:
    """(is_exception, pattern) for each line, in order."""
    out = []
    for raw in (REPO_ROOT / ".dockerignore").read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        line = line.lstrip("!").strip().strip("/")
        regex = ""
        i = 0
        while i < len(line):
            if line.startswith("**/", i):
                regex += "(?:.*/)?"
                i += 3
            elif line.startswith("**", i):
                regex += ".*"
                i += 2
            elif line[i] == "*":
                regex += "[^/]*"
                i += 1
            elif line[i] == "?":
                regex += "[^/]"
                i += 1
            else:
                regex += re.escape(line[i])
                i += 1
        out.append((negate, re.compile(regex + r"\Z")))
    return out


def excluded(path: str) -> bool:
    """Docker's rule: a pattern matches a path or any folder above it; the last matching
    line wins ("!" lines include again)."""
    parts = path.split("/")
    candidates = ["/".join(parts[: n + 1]) for n in range(len(parts))]
    result = False
    for negate, pattern in rules():
        if any(pattern.match(c) for c in candidates):
            result = not negate
    return result


def private_brands() -> list[str]:
    real = [
        p.name
        for p in (REPO_ROOT / "brands").iterdir()
        if p.is_dir() and p.name not in PUBLIC_BRANDS
    ]
    return [*real, "some-private-brand"]


@pytest.mark.parametrize("brand", private_brands())
def test_private_brands_never_reach_the_build(brand):
    for path in (f"brands/{brand}", f"brands/{brand}/brand.yaml", f"brands/{brand}/design/x.html"):
        assert excluded(path), f"{path} could be copied into the image"


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        ".env.example",
        "data/settings.json",
        "logs/usage.jsonl",
        ".demo/brands/example-brand/brand.yaml",
        "brands/example-brand/reports/r.md",
        ".git/config",
        ".venv/bin/python",
        "docs/brief.pdf",
    ],
)
def test_secrets_and_local_state_never_reach_the_build(path):
    assert excluded(path)


@pytest.mark.parametrize(
    "path",
    [
        "engine/web/app.py",
        "pyproject.toml",
        "uv.lock",
        "README.md",
        "brands/example-brand/brand.yaml",
        "brands/example-brand/knowledge/products.yaml",
        "brands/_template/brand.yaml",
    ],
)
def test_what_the_image_needs_is_included(path):
    assert not excluded(path)


def docker_works() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode == 0


@pytest.mark.docker
def test_the_built_image_holds_only_public_brands():
    """Builds the real image (cached after the first run), then lists /app/brands."""
    if not docker_works():
        pytest.skip("Docker is not installed or not running")
    build = subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, str(REPO_ROOT)],
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert build.returncode == 0, build.stderr[-2000:]
    listing = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "ls", IMAGE, "-A", "/app/brands"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert set(listing.stdout.split()) == PUBLIC_BRANDS
    secrets = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "sh", IMAGE, "-c",
         "ls -A /app; ls -A /app/data /app/logs"],
        capture_output=True,
        text=True,
        timeout=60,
    )  # fmt: skip
    names = secrets.stdout.split()
    assert ".env" not in names and "settings.json" not in names and ".git" not in names
    # The non-root user must be able to read the code (COPY keeps the host's file modes,
    # so a private checkout once made the app crash at start), but not change it.
    access = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "sh", IMAGE, "-c",
         "/app/.venv/bin/python -c 'import engine.web.app' && echo READ_OK;"
         " touch /app/engine/x 2>/dev/null || echo WRITE_BLOCKED"],
        capture_output=True,
        text=True,
        timeout=60,
    )  # fmt: skip
    assert "READ_OK" in access.stdout, access.stderr[-2000:]
    assert "WRITE_BLOCKED" in access.stdout


def test_render_blueprint_is_a_free_demo_with_no_secrets():
    import yaml

    from engine.config import Settings

    blueprint = yaml.safe_load((REPO_ROOT / "render.yaml").read_text())
    (service,) = blueprint["services"]
    assert service["runtime"] == "docker" and service["plan"] == "free"
    assert service["healthCheckPath"] == "/health"
    env = {e["key"]: e for e in service["envVars"]}
    assert env["DEMO_ONLY"]["value"] == "true" and env["LLM_PROVIDER"]["value"] == "gemini"
    assert env["DAILY_CALL_CAP"]["value"] == "150"
    for secret in ("GEMINI_API_KEY", "ALLOWED_ORIGIN"):
        assert env[secret] == {"key": secret, "sync": False}  # typed in the dashboard
    for e in service["envVars"]:  # every value is a known, harmless setting
        if "value" in e:
            assert e["key"].lower() in Settings.model_fields or e["key"] == "LLM_PROVIDER"
            assert not str(e["value"]).startswith(("sk-", "AIza"))
