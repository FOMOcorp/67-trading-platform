from datetime import datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
from catboost import CatBoostRegressor
from pydantic import BaseModel, PositiveInt, ValidationError

from .schemas import MarketFeatures, NewsCounts

NEWS_COLUMNS = (
    "positive_news_count_4h",
    "neutral_news_count_4h",
    "negative_news_count_4h",
)


class ModelManifest(BaseModel):
    feature_columns: list[str]
    horizon_minutes: PositiveInt
    step_minutes: PositiveInt
    news_window_minutes: PositiveInt
    news_delay_minutes: PositiveInt
    news_features: list[str]
    bert_model: str

    @property
    def news_model_version(self) -> str:
        return Path(self.bert_model).parent.name


class Predictor:
    def __init__(self, path: Path):
        self.manifest = ModelManifest.model_validate_json((path / "settings.json").read_text())
        self.model = CatBoostRegressor()
        self.model.load_model(str(path / "btc_catboost_15m_log.cbm"))
        columns = self.manifest.feature_columns
        expected = set(MarketFeatures.model_fields) | set(NEWS_COLUMNS)
        if (
            self.model.feature_names_ != columns
            or len(columns) != len(expected)
            or set(columns) != expected
            or tuple(self.manifest.news_features) != NEWS_COLUMNS
        ):
            raise ValueError("CatBoost columns do not match the API and settings.json")
        if (
            self.manifest.step_minutes, self.manifest.horizon_minutes,
            self.manifest.news_window_minutes, self.manifest.news_delay_minutes,
        ) != (15, 15, 240, 5):
            raise ValueError("CatBoost artifact must match the 15-minute forecast and the 4h/5m news contract")

    def predict(self, market: MarketFeatures, news: NewsCounts) -> float:
        fields = market.model_dump()
        fields.update(zip(NEWS_COLUMNS, (news.positive_count, news.neutral_count, news.negative_count)))
        vector = np.array([[fields[name] for name in self.manifest.feature_columns]], dtype=np.float32)
        return float(self.model.predict(vector, thread_count=1)[0])


class NewsError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class NewsClient:
    def __init__(self, client: httpx.Client):
        self.client = client

    def health(self) -> None:
        try:
            self.client.get("/health").raise_for_status()
        except httpx.HTTPError as error:
            raise NewsError(503, "news-features unavailable") from error

    def get_features(self, as_of: datetime, manifest: ModelManifest) -> NewsCounts:
        try:
            response = self.client.get("/features/forecast", params={"as_of": as_of.isoformat()})
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            code = error.response.status_code
            if code == 404:
                raise NewsError(404, "News features unavailable for this window") from error
            status = 503 if code == 503 else 502
            raise NewsError(status, "news-features could not supply the requested window") from error
        except httpx.RequestError as error:
            raise NewsError(503, "news-features unavailable") from error

        try:
            counts = NewsCounts.model_validate_json(response.content)
        except ValidationError as error:
            raise NewsError(502, "Invalid response from news-features") from error
        end = as_of - timedelta(minutes=manifest.news_delay_minutes)
        start = end - timedelta(minutes=manifest.news_window_minutes)
        if (
            counts.as_of != as_of or counts.window_start != start or counts.window_end != end
            or counts.model_version != manifest.news_model_version
        ):
            raise NewsError(502, "News window or model version does not match the CatBoost artifact")
        return counts
