import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .config import Settings, database_engine
from .database import ForwardCall
from .inference import NewsClient, Predictor
from .routes import router
from .runtime import Runtime, get_runtime

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings.from_env()
    model = Predictor(settings.artifact_dir)
    engine = database_engine()
    try:
        with httpx.Client(base_url=settings.news_url, timeout=30) as client:
            app.state.runtime = Runtime(settings, engine, model, NewsClient(client))
            yield
    finally:
        engine.dispose()


app = FastAPI(title="BTCUSDT CatBoost API", version="0.1.0", lifespan=lifespan)
app.include_router(router)


def save_call(engine: Engine, status_code: int, elapsed_ms: float) -> None:
    try:
        with Session(engine) as session:
            session.add(ForwardCall(status_code=status_code, latency_ms=elapsed_ms))
            session.commit()
    except SQLAlchemyError:
        log.warning("Could not save /forward statistics", exc_info=True)


@app.middleware("http")
async def time_forecast(
    request: Request, call_next: Callable[[Request], Coroutine[Any, Any, Response]],
) -> Response:
    if request.method != "POST" or request.url.path != "/forward":
        return await call_next(request)
    started = perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        runtime = get_runtime(request)
        await run_in_threadpool(save_call, runtime.engine, status_code, (perf_counter() - started) * 1000)
