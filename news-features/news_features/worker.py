import asyncio
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from .classifier import CryptoClassifier
from .config import Settings
from .storage import FeatureStore, NewsFeature

WINDOW = timedelta(hours=4)
FORECAST_DELAY = timedelta(minutes=5)
BTC_PATTERN = re.compile(r"\b(?:BTC|Bitcoin)\b", flags=re.IGNORECASE)
RETRY_SECONDS = 30
log = logging.getLogger("uvicorn.error")


def closed_window_end(now: datetime) -> datetime:
    now = now.astimezone(timezone.utc)
    return now.replace(hour=now.hour // 4 * 4, minute=0, second=0, microsecond=0)


def calculate_window(
    store: FeatureStore,
    classifier: CryptoClassifier,
    settings: Settings,
    end: datetime,
    *,
    forecast_as_of: datetime | None = None,
) -> NewsFeature:
    start = end - WINDOW
    counts: Counter[str] = Counter()
    for batch in store.text_batches(start, end, settings.batch_size, available_at=forecast_as_of):
        if forecast_as_of is not None:
            batch = [post for post in batch if BTC_PATTERN.search(post)]
        if batch:
            counts.update(classifier.predict(batch))
    return NewsFeature(
        window_start=start,
        window_end=end,
        positive_count=counts["bullish"],
        neutral_count=counts["neutral"],
        negative_count=counts["bearish"],
        model_version=settings.model_version,
    )


def process_window(
    store: FeatureStore, classifier: CryptoClassifier, settings: Settings, end: datetime,
) -> None:
    features = calculate_window(store, classifier, settings, end)
    store.save(features)
    log.info("News features for %s saved", end.isoformat())


async def run_worker(
    store: FeatureStore, classifier: CryptoClassifier, settings: Settings, stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        try:
            now = datetime.now(timezone.utc)
            closed = closed_window_end(now)
            last = await asyncio.to_thread(store.latest_window_end)
            end = last.astimezone(timezone.utc) + WINDOW if last is not None else closed
            if end <= closed:
                await asyncio.to_thread(process_window, store, classifier, settings, end)
                continue
            delay = max(0, (end - datetime.now(timezone.utc)).total_seconds())
        except Exception:
            log.exception("News feature calculation failed; retrying in %ds", RETRY_SECONDS)
            delay = RETRY_SECONDS

        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
