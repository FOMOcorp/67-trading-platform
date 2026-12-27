FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
RUN useradd --create-home app

COPY alembic.ini ./
COPY migrations migrations
COPY prediction_api prediction_api
COPY --from=checkpoint --chown=app:app /btc_catboost_15m_log.cbm /settings.json /model/

ENV PATH="/app/.venv/bin:$PATH" CATBOOST_ARTIFACT_DIR=/model
USER app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn prediction_api.app:app --host 0.0.0.0 --port 8000"]
