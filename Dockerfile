FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.10 /uv /bin/uv
ENV UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1 PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY pyproject.toml uv.lock LICENSE ./
RUN uv sync --locked --no-dev --no-cache --no-install-project
COPY anilibria_indexer ./anilibria_indexer
RUN uv sync --locked --no-dev --no-cache --no-editable \
  && install -d -o 10001 -g 10001 /data

ENV DATA_DIR=/data
VOLUME /data
USER 10001:10001
CMD ["anilibria-indexer"]
