# The public demo image (Render, or any container host).
#   docker build -t agent-demo .
#   docker run --rm -p 8000:8000 -e DEMO_ONLY=true -e LLM_PROVIDER=fake agent-demo
#
# It can never contain private brand data: .dockerignore keeps every brand folder except
# _template and example-brand out of the build context (tests/test_docker_context.py checks
# that), only those two are copied, and with DEMO_ONLY=true the app refuses to start if any
# other brand folder exists. Secrets come from the host's environment, never from the image.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/
WORKDIR /app
# PYTHONUNBUFFERED: logs appear at once in the host's log viewer.
# PYTHON_KEYRING_BACKEND: a container has no Keychain; keyring's "fail" backend makes every
#   read fall back to environment variables at once (engine/secrets.py).
# BRAND: the original page's brand (a demo brand, so it is allowed in DEMO_ONLY).
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring \
    BRAND=example-brand

# Dependencies first (cached between builds), then the code.
# --frozen: install exactly what uv.lock says, never re-resolve; --no-dev: no test tools.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY engine ./engine
COPY brands/_template ./brands/_template
COPY brands/example-brand ./brands/example-brand
RUN uv sync --frozen --no-dev

# A normal user, not root. It owns only the folders the app writes to (logs, panel
# settings, the demo brand's reports), so the code itself stays read-only for it.
# COPY keeps the build machine's file modes: a private checkout (600/700) would leave
# the code unreadable for this user. a+rX = everyone may read files and enter folders;
# root stays the owner, so the app still can't change its own code.
RUN chmod -R a+rX /app \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /app/logs /app/data /app/brands/example-brand/reports \
    && chown -R app /app/logs /app/data /app/brands/example-brand/reports
USER app

EXPOSE 8000
# 0.0.0.0 inside the container: its own 127.0.0.1 can't be reached from outside, and what
# is reachable is decided outside it (docker run -p, or Render's proxy).
# Render sets PORT; ${PORT:-8000} needs a shell, and `exec` hands the process over to
# uvicorn so it receives the stop signal directly and shuts down cleanly.
CMD ["sh", "-c", "exec /app/.venv/bin/uvicorn --factory engine.web.app:app_from_env --host 0.0.0.0 --port ${PORT:-8000}"]
