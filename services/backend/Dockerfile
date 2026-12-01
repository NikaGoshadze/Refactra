FROM node:24.22.3-bookworm-slim@sha256:873f586f3794f52281bd039bf02c048a0be08fde619338f9941bad1eb6b34530 AS typescript-tools
WORKDIR /tools
COPY package.json package-lock.json ./
COPY apps/web/package.json ./apps/web/package.json
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /usr/local/bin/uv
COPY --from=typescript-tools /usr/local/bin/node /usr/local/bin/node
COPY --from=typescript-tools /tools/node_modules/typescript /node_modules/typescript
COPY --from=typescript-tools /tools/node_modules/@types/react /node_modules/@types/react
COPY --from=typescript-tools /tools/node_modules/@types/react-dom /node_modules/@types/react-dom
COPY --from=typescript-tools /tools/node_modules/csstype /node_modules/csstype
# Git runs in sandbox containers of this image when the worker handles repository data.
RUN apt-get update && apt-get install --yes --no-install-recommends git && rm -rf /var/lib/apt/lists/*
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
WORKDIR /app
COPY services/backend/pyproject.toml services/backend/uv.lock ./
RUN uv sync --frozen --group validation --no-install-project
COPY services/backend/ ./
RUN uv sync --frozen --group validation && useradd --no-log-init --create-home --uid 10001 refactra && chown refactra:refactra /app
USER refactra
CMD ["uv", "run", "--no-sync", "uvicorn", "refactra.api:app", "--host", "0.0.0.0", "--port", "8000"]

# The test image is the runtime image, which already includes Git.
FROM runtime AS test
