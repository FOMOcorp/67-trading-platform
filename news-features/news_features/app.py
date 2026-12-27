import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, NonNegativeInt, field_validator
from sqlalchemy.exc import SQLAlchemyError

from .classifier import CryptoClassifier
from .config import Settings, database_engine
from .storage import FeatureStore, NewsFeature, SourcesUnavailable
from .worker import FORECAST_DELAY, calculate_window, run_worker


class FeatureResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    window_start: AwareDatetime
    window_end: AwareDatetime
    positive_count: NonNegativeInt
    neutral_count: NonNegativeInt
    negative_count: NonNegativeInt
    model_version: str
    computed_at: AwareDatetime

    @field_validator("window_start", "window_end", "computed_at")
    @classmethod
    def use_utc(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)


class ServiceInfo(BaseModel):
    model_version: str
    window_hours: Literal[4] = 4
    sources: tuple[str, str] = ("telegram.messages", "twitter.tweets")


class ForecastFeatures(FeatureResult):
    as_of: AwareDatetime


class Health(BaseModel):
    status: Literal["ok"] = "ok"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    classifier = CryptoClassifier(settings.model_dir)
    engine = database_engine()
    app.state.settings = settings
    app.state.store = FeatureStore(engine)
    app.state.classifier = classifier
    stop = asyncio.Event()
    worker = asyncio.create_task(run_worker(app.state.store, classifier, settings, stop))
    try:
        yield
    finally:
        stop.set()
        try:
            await worker
        finally:
            engine.dispose()


app = FastAPI(title="News Sentiment Features", lifespan=lifespan)


def get_store(request: Request) -> FeatureStore:
    return request.app.state.store


Store = Annotated[FeatureStore, Depends(get_store)]


@app.get("/info")
def info(request: Request) -> ServiceInfo:
    return ServiceInfo(model_version=request.app.state.settings.model_version)


@app.get("/health")
def health(store: Store) -> Health:
    try:
        ready = store.sources_ready()
    except SQLAlchemyError as error:
        raise HTTPException(503, "PostgreSQL unavailable") from error
    if not ready:
        raise HTTPException(503, "Source tables unavailable")
    return Health()


def _read_result(store: FeatureStore, end: AwareDatetime | None = None) -> FeatureResult:
    try:
        result: NewsFeature | None = store.latest() if end is None else store.get(end)
    except SQLAlchemyError as error:
        raise HTTPException(503, "Feature store unavailable") from error
    if result is None:
        raise HTTPException(404, "Window has not been processed")
    return FeatureResult.model_validate(result)


@app.get("/features/latest")
def latest_features(store: Store) -> FeatureResult:
    return _read_result(store)


@app.get("/features")
def features(store: Store, window_end: AwareDatetime) -> FeatureResult:
    return _read_result(store, window_end)


@app.get("/features/forecast")
def forecast_features(request: Request, store: Store, as_of: AwareDatetime) -> ForecastFeatures:
    """Скользящее окно BTC для CatBoost, 4 часа с отступом 5 минут."""
    at = as_of.astimezone(timezone.utc)
    if at.minute % 15 or at.second or at.microsecond or at > datetime.now(timezone.utc):
        raise HTTPException(400, "as_of must be a closed 15-minute UTC boundary")
    try:
        result = calculate_window(
            store, request.app.state.classifier, request.app.state.settings,
            at - FORECAST_DELAY, forecast_as_of=at,
        )
    except (SourcesUnavailable, SQLAlchemyError) as error:
        raise HTTPException(503, "News sources unavailable") from error
    return ForecastFeatures(
        as_of=at, window_start=result.window_start, window_end=result.window_end,
        positive_count=result.positive_count, neutral_count=result.neutral_count,
        negative_count=result.negative_count, model_version=result.model_version,
        computed_at=datetime.now(timezone.utc),
    )
