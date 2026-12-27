from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, Integer, Text, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from .schemas import StatsResult

SCHEMA = "catboost"


class Base(DeclarativeBase):
    pass


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = {"schema": SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(Text)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    target_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    horizon_minutes: Mapped[int] = mapped_column(Integer)
    forecast_log_return_x100: Mapped[float] = mapped_column(Float)
    direction: Mapped[str] = mapped_column(Text)
    model_version: Mapped[str] = mapped_column(Text)
    news_model_version: Mapped[str] = mapped_column(Text)
    positive_news_count_4h: Mapped[int] = mapped_column(Integer)
    neutral_news_count_4h: Mapped[int] = mapped_column(Integer)
    negative_news_count_4h: Mapped[int] = mapped_column(Integer)
    market_features: Mapped[dict[str, float | None]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ForwardCall(Base):
    __tablename__ = "forward_calls"
    __table_args__ = {"schema": SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status_code: Mapped[int] = mapped_column(Integer)
    latency_ms: Mapped[float] = mapped_column(Float)


def forward_stats(session: Session) -> StatsResult:
    total, successful, p50, p95 = session.execute(select(
        func.count(ForwardCall.id),
        func.count(ForwardCall.id).filter(ForwardCall.status_code.between(200, 299)),
        func.percentile_cont(0.5).within_group(ForwardCall.latency_ms),
        func.percentile_cont(0.95).within_group(ForwardCall.latency_ms),
    )).one()
    return StatsResult(
        requests=total, successful=successful, errors=total - successful,
        p50_ms=p50, p95_ms=p95,
    )
