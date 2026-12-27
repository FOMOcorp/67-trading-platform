"""PostgreSQL-хранилище котировок Lighter."""

from datetime import datetime
from decimal import Decimal

import psycopg

QUOTE_FIELDS = (
    "mark_price",
    "index_price",
    "last_trade_price",
    "best_bid_price",
    "best_ask_price",
    "mid_price",
    "current_funding_rate",
    "daily_price_change",
    "daily_quote_token_volume",
)

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS lighter;
CREATE TABLE IF NOT EXISTS lighter.prices (
    id                       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    network                  TEXT NOT NULL,
    ts_utc                   TIMESTAMPTZ NOT NULL,
    symbol                   TEXT NOT NULL,
    market_id                BIGINT,
    mark_price               NUMERIC,
    index_price              NUMERIC,
    last_trade_price         NUMERIC,
    best_bid_price           NUMERIC,
    best_ask_price           NUMERIC,
    mid_price                NUMERIC,
    current_funding_rate     NUMERIC,
    daily_price_change       NUMERIC,
    daily_quote_token_volume NUMERIC
);
CREATE INDEX IF NOT EXISTS idx_prices_network_symbol_ts ON lighter.prices (network, symbol, ts_utc);
"""

_COLUMNS = ("network", "ts_utc", "symbol", "market_id", *QUOTE_FIELDS)
_PLACEHOLDERS = ", ".join(["%s"] * len(_COLUMNS))
INSERT = f"INSERT INTO lighter.prices ({', '.join(_COLUMNS)}) VALUES ({_PLACEHOLDERS})"


async def connect(database_url: str) -> psycopg.AsyncConnection:
    conn = await psycopg.AsyncConnection.connect(database_url, autocommit=True, connect_timeout=5)
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('trading_platform.lighter'))")
            await conn.execute(SCHEMA)
    except BaseException:
        await conn.close()
        raise
    return conn


async def save_prices(conn: psycopg.AsyncConnection, network: str, ts: str, stats: list[dict]) -> None:
    received_at = datetime.fromisoformat(ts)
    rows = []
    for market in stats:
        market_id = market.get("market_id")
        quote = [market.get(name) for name in QUOTE_FIELDS]
        rows.append((
            network,
            received_at,
            str(market["symbol"]).upper(),
            int(market_id) if market_id not in (None, "") else None,
            *(Decimal(str(value)) if value not in (None, "") else None for value in quote),
        ))
    async with conn.transaction(), conn.cursor() as cursor:
        await cursor.executemany(INSERT, rows)
