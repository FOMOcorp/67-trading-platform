from collections.abc import Iterator
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Engine, Integer, Text, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

FEATURE_SCHEMA = "features"
FEATURE_TABLE = "news_sentiment_4h"

_SOURCE_TABLES = text("""
    SELECT to_regclass('telegram.messages') IS NOT NULL
       AND to_regclass('twitter.tweets') IS NOT NULL
""")
_POSTS = text("""
    SELECT text FROM telegram.messages
    WHERE date >= :start AND date < :end AND received_at <= :available_at AND text IS NOT NULL
    UNION ALL
    SELECT text FROM twitter.tweets
    WHERE created_at >= :start AND created_at < :end AND received_at <= :available_at AND text IS NOT NULL
""")


class Base(DeclarativeBase):
    pass


class NewsFeature(Base):
    __tablename__ = FEATURE_TABLE
    __table_args__ = (
        CheckConstraint(
            "positive_count >= 0 AND neutral_count >= 0 AND negative_count >= 0",
            name="news_sentiment_nonnegative_counts",
        ),
        {"schema": FEATURE_SCHEMA},
    )

    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    positive_count: Mapped[int] = mapped_column(Integer)
    neutral_count: Mapped[int] = mapped_column(Integer)
    negative_count: Mapped[int] = mapped_column(Integer)
    model_version: Mapped[str] = mapped_column(Text)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SourcesUnavailable(RuntimeError):
    pass


class FeatureStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def sources_ready(self) -> bool:
        with self.engine.connect() as conn:
            return bool(conn.scalar(_SOURCE_TABLES))

    def text_batches(
        self, start: datetime, end: datetime, batch_size: int, *, available_at: datetime | None = None,
    ) -> Iterator[list[str]]:
        with self.engine.connect() as conn:
            if not conn.scalar(_SOURCE_TABLES):
                raise SourcesUnavailable("Waiting for telegram.messages and twitter.tweets")
            with conn.execution_options(yield_per=batch_size).execute(
                _POSTS, {"start": start, "end": end, "available_at": available_at or end}
            ) as result:
                for partition in result.scalars().partitions():
                    batch = [post.strip() for post in partition if post.strip()]
                    if batch:
                        yield batch

    def save(self, feature: NewsFeature) -> None:
        statement = insert(NewsFeature).values(
            window_start=feature.window_start,
            window_end=feature.window_end,
            positive_count=feature.positive_count,
            neutral_count=feature.neutral_count,
            negative_count=feature.negative_count,
            model_version=feature.model_version,
        ).on_conflict_do_nothing(index_elements=[NewsFeature.window_end])
        with self.engine.begin() as conn:
            conn.execute(statement)

    def get(self, end: datetime) -> NewsFeature | None:
        with Session(self.engine) as session:
            return session.get(NewsFeature, end)

    def latest(self) -> NewsFeature | None:
        with Session(self.engine) as session:
            return session.scalar(select(NewsFeature).order_by(NewsFeature.window_end.desc()).limit(1))

    def latest_window_end(self) -> datetime | None:
        with Session(self.engine) as session:
            return session.scalar(select(func.max(NewsFeature.window_end)))
