from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    NonNegativeInt,
    PositiveInt,
    field_validator,
)

Direction = Literal["up", "down", "flat"]
Role = Literal["admin", "viewer"]
FeatureValue = Annotated[FiniteFloat, Field(ge=-3.4028234e38, le=3.4028234e38)]


class MarketFeatures(BaseModel):
    """Рыночные признаки из ноутбука, в варианте с лог-доходностями."""

    model_config = ConfigDict(extra="forbid")

    return_1h: FeatureValue
    return_4h: FeatureValue
    return_12h: FeatureValue
    return_24h: FeatureValue
    volatility_4h: FeatureValue
    ma_gap_4h: FeatureValue
    volatility_12h: FeatureValue
    ma_gap_12h: FeatureValue
    volatility_24h: FeatureValue
    ma_gap_24h: FeatureValue
    volume_ratio_4h: FeatureValue
    volume_ratio_24h: FeatureValue
    range: FeatureValue
    body: FeatureValue
    close_position: FeatureValue
    return_72h: FeatureValue
    volatility_72h: FeatureValue
    ma_gap_72h: FeatureValue
    volume_ratio_72h: FeatureValue
    return_168h: FeatureValue
    volatility_168h: FeatureValue
    ma_gap_168h: FeatureValue
    volume_ratio_168h: FeatureValue
    return_336h: FeatureValue
    volatility_336h: FeatureValue
    ma_gap_336h: FeatureValue
    volume_ratio_336h: FeatureValue
    position_in_range_24h: FeatureValue | None
    price_zscore_168h: FeatureValue | None
    kalman_gap_qr_0p1: FeatureValue | None
    kalman_slope_1h_qr_0p1: FeatureValue | None
    kalman_gap_vol_scaled_qr_0p1: FeatureValue | None


class ForwardRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = "BTCUSDT"
    horizon_minutes: PositiveInt = 15
    as_of: AwareDatetime
    market_features: MarketFeatures


class NewsCounts(BaseModel):
    as_of: AwareDatetime
    window_start: AwareDatetime
    window_end: AwareDatetime
    positive_count: NonNegativeInt
    neutral_count: NonNegativeInt
    negative_count: NonNegativeInt
    model_version: str


class PredictionResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    symbol: str
    as_of: AwareDatetime
    target_time: AwareDatetime
    horizon_minutes: int
    forecast_log_return_x100: FiniteFloat
    direction: Direction
    model_version: str
    news_model_version: str
    positive_news_count_4h: NonNegativeInt
    neutral_news_count_4h: NonNegativeInt
    negative_news_count_4h: NonNegativeInt
    created_at: AwareDatetime

    @field_validator("as_of", "target_time", "created_at", mode="before")
    @classmethod
    def timestamps_in_utc(cls, value: object) -> object:
        if isinstance(value, datetime):
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return value


class ModelInfo(BaseModel):
    description: str
    model_version: str
    symbol: Literal["BTCUSDT"] = "BTCUSDT"
    horizon_minutes: int
    market_feature_count: int
    feature_columns: list[str]
    news_window_minutes: int
    news_delay_minutes: int
    news_model_version: str


class HealthResult(BaseModel):
    status: Literal["ok"] = "ok"


class TokenResult(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class TokenClaims(BaseModel):
    sub: Literal["admin", "viewer"]
    role: Role


class DeleteResult(BaseModel):
    deleted_id: int


class StatsResult(BaseModel):
    requests: int
    successful: int
    errors: int
    p50_ms: float | None
    p95_ms: float | None
