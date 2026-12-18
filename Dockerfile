# The owner's web page in a container (S4-08):
#   docker build -t brand-agents .
#   docker run --rm -p 8000:8000 --env-file .env -v "$PWD/brands/<brand>:/app/brands/<brand>" brand-agents
# The private brand folder is MOUNTED at run time, never copied into the image, so an image
# can be shared without leaking the brand. Secrets come from --env-file, never from the image.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# Dependencies first (cached between builds), then the code.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY engine ./engine
COPY brands/_template ./brands/_template
COPY brands/example-brand ./brands/example-brand
RUN uv sync --locked --no-dev

# Run as a normal user, not root.
RUN useradd --create-home app && mkdir -p /app/logs && chown -R app /app
USER app

EXPOSE 8000
# 0.0.0.0 inside the container; publish the port only to localhost unless behind HTTPS.
CMD ["/app/.venv/bin/engine", "web", "--host", "0.0.0.0", "--port", "8000"]
