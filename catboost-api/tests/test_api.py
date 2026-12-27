from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from prediction_api.app import app
from prediction_api.config import Settings
from prediction_api.database import Base, ForwardCall
from prediction_api.inference import NEWS_COLUMNS, ModelManifest, NewsClient
from prediction_api.runtime import Runtime
from prediction_api.schemas import ForwardRequest, MarketFeatures, NewsCounts

AT = datetime(2026, 10, 30, 21, 45, tzinfo=timezone.utc)


class TestPredictor:
    __test__ = False

    def __init__(self) -> None:
        self.manifest = ModelManifest(
            feature_columns=[*MarketFeatures.model_fields, *NEWS_COLUMNS],
            horizon_minutes=15,
            step_minutes=15,
            news_window_minutes=240,
            news_delay_minutes=5,
            news_features=list(NEWS_COLUMNS),
            bert_model="finbert_full_labels/best_model",
        )

    def predict(self, market: MarketFeatures, news: NewsCounts) -> float:
        assert news.positive_count == 4
        assert market.return_1h == 0.01
        return 0.025


def mock_news(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/health":
        return httpx.Response(200, json={"status": "ok"})
    assert request.url.path == "/features/forecast"
    assert request.url.params["as_of"] == AT.isoformat()
    return httpx.Response(200, json={
        "as_of": AT.isoformat(),
        "window_start": (AT - timedelta(minutes=245)).isoformat(),
        "window_end": (AT - timedelta(minutes=5)).isoformat(),
        "positive_count": 4,
        "neutral_count": 6,
        "negative_count": 2,
        "model_version": "finbert_full_labels",
    })


@pytest.fixture
def client() -> Iterator[TestClient]:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False},
        execution_options={"schema_translate_map": {"catboost": None}},
    )
    Base.metadata.create_all(engine)
    settings = Settings(
        artifact_dir=Path("/unused"), model_version="test", news_url="http://news-features",
        jwt_secret="test-only-secret-" * 3, admin_password="admin-test", viewer_password="viewer-test",
    )
    with httpx.Client(base_url=settings.news_url, transport=httpx.MockTransport(mock_news)) as upstream:
        app.state.runtime = Runtime(settings, engine, TestPredictor(), NewsClient(upstream))
        try:
            yield TestClient(app)
        finally:
            if hasattr(app.state, "runtime"):
                del app.state.runtime
            engine.dispose()


def make_forward_request() -> ForwardRequest:
    return ForwardRequest(
        as_of=AT, market_features=MarketFeatures.model_validate(
            dict.fromkeys(MarketFeatures.model_fields, 0.01),
        ),
    )


def token_headers(client: TestClient, username: str) -> dict[str, str]:
    response = client.post("/auth/token", data={"username": username, "password": username + "-test"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_info(client: TestClient) -> None:
    response = client.get("/info")
    assert response.status_code == 200
    assert response.json()["market_feature_count"] == 32
    assert response.json()["news_delay_minutes"] == 5
    assert client.get("/health").status_code == 200


def test_validation_and_statistics(client: TestClient) -> None:
    assert client.post("/forward", json={}).status_code == 422
    body = make_forward_request().model_copy(update={"symbol": "ETHUSDT"})
    assert client.post("/forward", content=body.model_dump_json(),
                       headers={"Content-Type": "application/json"}).status_code == 400
    with Session(app.state.runtime.engine) as session:
        assert session.scalars(select(ForwardCall.status_code).order_by(ForwardCall.id)).all() == [422, 400]


def test_forward_history_and_permissions(client: TestClient) -> None:
    response = client.post("/forward", json=make_forward_request().model_dump(mode="json"))
    assert response.status_code == 201
    data = response.json()
    assert data["positive_news_count_4h"] == 4
    assert data["direction"] == "up"
    assert data["target_time"] == "2026-10-30T22:00:00Z"
    prediction_id = data["id"]
    query = {"prediction_id": prediction_id}

    assert client.delete("/history", params=query).status_code == 401
    assert client.delete("/history", params=query, headers={"Authorization": "Bearer malformed"}).status_code == 401
    viewer = token_headers(client, "viewer")
    assert client.delete("/history", params=query, headers=viewer).status_code == 403
    assert client.get("/history", headers=viewer).json() == [data]
    admin = token_headers(client, "admin")
    assert client.delete("/history", params=query, headers=admin).json() == {"deleted_id": prediction_id}
    assert client.delete("/history", params=query, headers=admin).status_code == 404
    assert client.get("/history", headers=viewer).json() == []


def test_wrong_news_window_is_rejected(client: TestClient) -> None:
    def wrong_window(request: httpx.Request) -> httpx.Response:
        answer = mock_news(request).json()
        answer["window_end"] = AT.isoformat()
        return httpx.Response(200, json=answer)

    with httpx.Client(base_url="http://news-features", transport=httpx.MockTransport(wrong_window)) as upstream:
        runtime = app.state.runtime
        app.state.runtime = Runtime(runtime.settings, runtime.engine, runtime.model, NewsClient(upstream))
        try:
            response = client.post("/forward", json=make_forward_request().model_dump(mode="json"))
            assert response.status_code == 502
        finally:
            app.state.runtime = runtime
