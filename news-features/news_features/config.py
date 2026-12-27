import os
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url

DEFAULT_MODEL = (
    Path(__file__).resolve().parents[2]
    / "ml_tasks/results/crypto_bert/finbert_full_labels/best_model"
)


@dataclass(frozen=True)
class Settings:
    model_dir: Path
    model_version: str
    batch_size: int

    @classmethod
    def from_env(cls) -> "Settings":
        batch_size = int(os.getenv("NEWS_BATCH_SIZE", "32"))
        if batch_size < 1:
            raise ValueError("NEWS_BATCH_SIZE must be positive")
        return cls(
            model_dir=Path(os.getenv("NEWS_MODEL_DIR") or DEFAULT_MODEL),
            model_version=os.getenv("NEWS_MODEL_VERSION", "finbert_full_labels"),
            batch_size=batch_size,
        )


def database_engine() -> Engine:
    url = make_url(os.environ["DATABASE_URL"])
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername != "postgresql+psycopg":
        raise ValueError("DATABASE_URL must point to PostgreSQL")
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
