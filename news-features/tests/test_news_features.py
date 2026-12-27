from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from news_features.app import app, get_store
from news_features.config import Settings
from news_features.storage import NewsFeature
from news_features.worker import FORECAST_DELAY, WINDOW, calculate_window, closed_window_end, process_window

END = datetime(2026, 12, 27, 16, tzinfo=timezone.utc)
START = END.replace(hour=12)


def test_window_uses_closed_utc_boundary():
    assert closed_window_end(datetime.fromisoformat("2026-12-27T18:59:59+03:00")) == START
    assert closed_window_end(datetime.fromisoformat("2026-12-27T19:00:00+03:00")) == END


def test_worker_aggregates_all_batches():
    class Store:
        def text_batches(self, start, end, size, *, available_at):
            assert (start, end, size) == (START, END, 2)
            assert available_at is None
            yield ["bullish", "bearish"]
            yield ["bullish", "neutral"]

        def save(self, feature):
            self.result = feature

    class Classifier:
        def predict(self, batch):
            return batch

    store = Store()
    process_window(store, Classifier(), Settings(Path("/unused"), "test", 2), END)
    assert store.result.window_end == END
    assert (store.result.positive_count, store.result.neutral_count, store.result.negative_count) == (2, 1, 1)


def test_forecast_window_filters_btc_and_uses_availability_cutoff():
    class Store:
        def text_batches(self, start, end, size, *, available_at):
            assert end == END - FORECAST_DELAY
            assert start == end - WINDOW
            assert available_at == END
            yield ["BTC jumps", "Bitcoin is flat today", "ETH jumps", "WBTC supply"]

    class Classifier:
        def predict(self, batch):
            assert batch == ["BTC jumps", "Bitcoin is flat today"]
            return ["bullish", "neutral"]

    result = calculate_window(
        Store(), Classifier(), Settings(Path("/unused"), "test", 4),
        END - FORECAST_DELAY, forecast_as_of=END,
    )
    assert (result.positive_count, result.neutral_count, result.negative_count) == (1, 1, 0)


def test_api_serves_saved_counts():
    utc_plus_three = timezone(timedelta(hours=3))

    class Store:
        def latest(self):
            return NewsFeature(
                window_start=START.astimezone(utc_plus_three),
                window_end=END.astimezone(utc_plus_three), positive_count=4,
                neutral_count=2, negative_count=1, model_version="test",
                computed_at=END.astimezone(utc_plus_three),
            )

        def get(self, end):
            return self.latest() if end == END else None

    app.dependency_overrides[get_store] = Store
    try:
        client = TestClient(app)
        response = client.get("/features/latest")
        assert response.status_code == 200
        assert response.json()["positive_count"] == 4
        assert response.json()["window_end"] == "2026-12-27T16:00:00Z"
        assert client.get("/features", params={"window_end": END.isoformat()}).json() == response.json()
        assert client.get("/features", params={"window_end": "2026-12-27T16:00:00"}).status_code == 422
        assert client.get("/features", params={"window_end": START.isoformat()}).status_code == 404
    finally:
        app.dependency_overrides.clear()
