from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError

from .auth import current_user, issue_token, require_admin
from .database import Prediction, forward_stats
from .inference import NewsError
from .runtime import DbSession, RuntimeDep
from .schemas import (
    DeleteResult,
    Direction,
    ForwardRequest,
    HealthResult,
    MarketFeatures,
    ModelInfo,
    PredictionResult,
    StatsResult,
    TokenResult,
)

router = APIRouter()


@router.get("/info", summary="Сведения о модели")
def info(runtime: RuntimeDep) -> ModelInfo:
    manifest = runtime.model.manifest
    return ModelInfo(
        description="CatBoostRegressor прогнозирует лог-доходность BTCUSDT по рынку и новостям.",
        model_version=runtime.settings.model_version,
        horizon_minutes=manifest.horizon_minutes,
        market_feature_count=len(MarketFeatures.model_fields),
        feature_columns=manifest.feature_columns,
        news_window_minutes=manifest.news_window_minutes,
        news_delay_minutes=manifest.news_delay_minutes,
        news_model_version=manifest.news_model_version,
    )


@router.get("/health", summary="Готовность базы и сервиса новостей",
            responses={503: {"description": "Зависимость недоступна"}})
def health(runtime: RuntimeDep, session: DbSession) -> HealthResult:
    try:
        session.execute(text("SELECT 1"))
        runtime.news.health()
    except (SQLAlchemyError, NewsError) as error:
        raise HTTPException(503, "Prediction dependencies unavailable") from error
    return HealthResult()


@router.post(
    "/forward", status_code=status.HTTP_201_CREATED, summary="Прогноз и запись в историю",
    responses={
        400: {"description": "Неподдерживаемая пара, горизонт или момент прогноза"},
        404: {"description": "Для среза нет новостных признаков"},
        502: {"description": "Ответ news-features несовместим с моделью"},
        503: {"description": "Новостные признаки или PostgreSQL временно недоступны"},
    },
)
def forward(body: ForwardRequest, runtime: RuntimeDep, session: DbSession) -> PredictionResult:
    """Получает 32 рыночных признака и подгружает три счётчика CryptoBERT."""
    manifest = runtime.model.manifest
    if body.symbol != "BTCUSDT" or body.horizon_minutes != manifest.horizon_minutes:
        raise HTTPException(400, "Only BTCUSDT and a 15-minute horizon are supported")
    at = body.as_of.astimezone(timezone.utc)
    if at.minute % manifest.step_minutes or at.second or at.microsecond or at > datetime.now(timezone.utc):
        raise HTTPException(400, "as_of must be a closed 15-minute UTC boundary")

    try:
        news = runtime.news.get_features(at, manifest)
    except NewsError as error:
        raise HTTPException(error.status, str(error)) from error
    forecast = runtime.model.predict(body.market_features, news)
    direction: Direction = "up" if forecast > 0 else "down" if forecast < 0 else "flat"
    row = Prediction(
        symbol=body.symbol,
        as_of=at,
        target_time=at + timedelta(minutes=manifest.horizon_minutes),
        horizon_minutes=manifest.horizon_minutes,
        forecast_log_return_x100=forecast,
        direction=direction,
        model_version=runtime.settings.model_version,
        news_model_version=news.model_version,
        positive_news_count_4h=news.positive_count,
        neutral_news_count_4h=news.neutral_count,
        negative_news_count_4h=news.negative_count,
        market_features=body.market_features.model_dump(),
    )
    try:
        session.add(row)
        session.flush()
        result = PredictionResult.model_validate(row)
        session.commit()
    except SQLAlchemyError as error:
        raise HTTPException(503, "Could not save prediction") from error
    return result


@router.post("/auth/token", summary="Выдать JWT",
             responses={401: {"description": "Неверные учётные данные"}})
def token(form: Annotated[OAuth2PasswordRequestForm, Depends()], runtime: RuntimeDep) -> TokenResult:
    return TokenResult(access_token=issue_token(runtime.settings, form.username, form.password))


@router.get(
    "/history", dependencies=[Depends(current_user)], summary="История предсказаний",
    responses={401: {"description": "Требуется JWT"}},
)
def history(session: DbSession, limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[PredictionResult]:
    try:
        rows = session.scalars(select(Prediction).order_by(Prediction.id.desc()).limit(limit))
        return [PredictionResult.model_validate(row) for row in rows]
    except SQLAlchemyError as error:
        raise HTTPException(503, "Prediction history unavailable") from error


@router.delete(
    "/history", dependencies=[Depends(require_admin)], summary="Удалить запись прогноза",
    responses={
        401: {"description": "Требуется JWT"},
        403: {"description": "Требуется роль admin"},
        404: {"description": "Запись не найдена"},
    },
)
def delete_history(session: DbSession, prediction_id: Annotated[int, Query(gt=0)]) -> DeleteResult:
    try:
        deleted = session.scalar(
            delete(Prediction).where(Prediction.id == prediction_id).returning(Prediction.id),
        )
        if deleted is None:
            raise HTTPException(404, "Prediction not found")
        session.commit()
    except SQLAlchemyError as error:
        raise HTTPException(503, "Prediction history unavailable") from error
    return DeleteResult(deleted_id=deleted)


@router.get("/stats", summary="Вызовы POST /forward и задержка p50/p95")
def stats(session: DbSession) -> StatsResult:
    try:
        return forward_stats(session)
    except SQLAlchemyError as error:
        raise HTTPException(503, "Prediction statistics unavailable") from error
