# serbia-address-mcp, HTTP transport, with the address database baked in.
#
# The database is not built here: CI pulls the newest `data-*` release into
# build/addresses.sqlite first (see .github/workflows/deploy.yml), so the image tag pins
# both the code version and the data.
#
#   uv run serbia-address-mcp data pull && mkdir -p build \
#     && cp -L ~/.local/share/serbia-address-mcp/current.sqlite build/addresses.sqlite
#   docker build -t serbia-address-mcp .
#   docker run -p 8080:8080 serbia-address-mcp

FROM python:3.14-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable

FROM python:3.14-slim-bookworm
RUN useradd --system --uid 10001 --home-dir /app app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY build/addresses.sqlite /data/addresses.sqlite
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    SERBIA_ADDRESS_DB=/data/addresses.sqlite \
    SERBIA_ADDRESS_RELEASE_REPO= \
    PORT=8080
USER app
EXPOSE 8080
CMD ["serbia-address-mcp", "serve", "--transport", "http", "--host", "0.0.0.0"]
