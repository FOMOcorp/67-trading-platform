FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
RUN useradd --create-home app

COPY alembic.ini ./
COPY news_features news_features
COPY migrations migrations
COPY --from=checkpoint --chown=app:app /config.json /tokenizer.json /tokenizer_config.json /special_tokens_map.json /vocab.txt /model.safetensors /model/

ENV PATH="/app/.venv/bin:$PATH" NEWS_MODEL_DIR=/model
USER app
EXPOSE 8001
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn news_features.app:app --host 0.0.0.0 --port 8001"]
