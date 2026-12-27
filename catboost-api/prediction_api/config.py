import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url

DEFAULT_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[2] / "ml_tasks/results/btc_catboost_15m_log_returns_news"
)


@dataclass(frozen=True)
class Settings:
    artifact_dir: Path
    model_version: str
    news_url: str
    jwt_secret: str = field(repr=False)
    admin_password: str = field(repr=False)
    viewer_password: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls) -> "Settings":
        secret = os.getenv("CATBOOST_JWT_SECRET", "")
        password = os.getenv("CATBOOST_ADMIN_PASSWORD", "")
        if len(secret.encode()) < 32:
            raise ValueError("CATBOOST_JWT_SECRET must contain at least 32 bytes")
        if not password.strip():
            raise ValueError("CATBOOST_ADMIN_PASSWORD is required")
        return cls(
            artifact_dir=Path(os.getenv("CATBOOST_ARTIFACT_DIR") or DEFAULT_ARTIFACT_DIR),
            model_version=os.getenv("CATBOOST_MODEL_VERSION", "btc_catboost_15m_log_news"),
            news_url=os.getenv("CATBOOST_NEWS_URL", "http://127.0.0.1:8001"),
            jwt_secret=secret,
            admin_password=password,
            viewer_password=os.getenv("CATBOOST_VIEWER_PASSWORD") or None,
        )


def database_engine() -> Engine:
    url = make_url(os.environ["DATABASE_URL"])
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername != "postgresql+psycopg":
        raise ValueError("DATABASE_URL must point to PostgreSQL")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
