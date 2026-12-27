"""Хранение твитов и курсоров загрузки в SQLite или PostgreSQL."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import psycopg

SCHEMA = """
CREATE TABLE IF NOT EXISTS tweets (
    tweet_id            INTEGER PRIMARY KEY,
    account             TEXT NOT NULL,
    author_id           TEXT,
    author_username     TEXT,
    author_name         TEXT,
    created_at          TEXT NOT NULL,
    text                TEXT,
    lang                TEXT,
    url                 TEXT,
    is_reply            INTEGER NOT NULL,
    in_reply_to_id      TEXT,
    conversation_id     TEXT,
    quoted_tweet_id     TEXT,
    retweeted_tweet_id  TEXT,
    like_count          INTEGER,
    retweet_count       INTEGER,
    reply_count         INTEGER,
    quote_count         INTEGER,
    view_count          INTEGER,
    bookmark_count      INTEGER,
    raw                 TEXT NOT NULL,
    received_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tweets_account_created ON tweets (account, created_at);
CREATE INDEX IF NOT EXISTS idx_tweets_created ON tweets (created_at);

-- докуда догружена история: cursor_time — время самого старого загруженного твита
CREATE TABLE IF NOT EXISTS history_state (
    account      TEXT PRIMARY KEY,
    cursor_time  TEXT,
    empty_pages  INTEGER NOT NULL DEFAULT 0,
    exhausted    INTEGER NOT NULL DEFAULT 0,
    updated_at   TEXT NOT NULL
);
"""

POSTGRES_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS twitter;
CREATE TABLE IF NOT EXISTS twitter.tweets (
    tweet_id            BIGINT PRIMARY KEY,
    account             TEXT NOT NULL,
    author_id           TEXT,
    author_username     TEXT,
    author_name         TEXT,
    created_at          TIMESTAMPTZ NOT NULL,
    text                TEXT,
    lang                TEXT,
    url                 TEXT,
    is_reply            INTEGER NOT NULL,
    in_reply_to_id      TEXT,
    conversation_id     TEXT,
    quoted_tweet_id     TEXT,
    retweeted_tweet_id  TEXT,
    like_count          BIGINT,
    retweet_count       BIGINT,
    reply_count         BIGINT,
    quote_count         BIGINT,
    view_count          BIGINT,
    bookmark_count      BIGINT,
    raw                 TEXT NOT NULL,
    received_at         TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tweets_account_created ON twitter.tweets (account, created_at);
CREATE INDEX IF NOT EXISTS idx_tweets_created ON twitter.tweets (created_at);
CREATE TABLE IF NOT EXISTS twitter.history_state (
    account      TEXT PRIMARY KEY,
    cursor_time  TIMESTAMPTZ,
    empty_pages  INTEGER NOT NULL DEFAULT 0,
    exhausted    INTEGER NOT NULL DEFAULT 0,
    updated_at   TIMESTAMPTZ NOT NULL
);
"""

COLUMNS = (
    "tweet_id",
    "account",
    "author_id",
    "author_username",
    "author_name",
    "created_at",
    "text",
    "lang",
    "url",
    "is_reply",
    "in_reply_to_id",
    "conversation_id",
    "quoted_tweet_id",
    "retweeted_tweet_id",
    "like_count",
    "retweet_count",
    "reply_count",
    "quote_count",
    "view_count",
    "bookmark_count",
    "raw",
    "received_at",
)


def parse_created_at(value: str) -> datetime:
    """createdAt от twitterapi.io: «Tue Dec 10 07:00:30 +0000 2024»; ISO тоже принимаем."""
    try:
        date = datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if date.tzinfo is None:
        raise ValueError(f"нет часового пояса в дате {value!r}")
    return date.astimezone(timezone.utc)


def _nested_id(tweet: dict, key: str) -> str | None:
    nested = tweet.get(key)
    return str(nested["id"]) if isinstance(nested, dict) and nested.get("id") else None


def _str(value) -> str | None:
    return str(value) if value not in (None, "") else None


def _stored_datetime(value: datetime | str | None) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return datetime.fromisoformat(value) if value else None


def tweet_row(tweet: dict, account: str) -> dict:
    """Строка таблицы tweets из твита в формате twitterapi.io."""
    author = tweet.get("author") or {}
    return {
        "tweet_id": int(tweet["id"]),
        "account": account,
        "author_id": _str(author.get("id")),
        "author_username": author.get("userName"),
        "author_name": author.get("name"),
        "created_at": parse_created_at(tweet["createdAt"]).isoformat(),
        "text": tweet.get("text"),
        "lang": tweet.get("lang"),
        "url": tweet.get("url") or tweet.get("twitterUrl"),
        "is_reply": int(bool(tweet.get("isReply"))),
        "in_reply_to_id": _str(tweet.get("inReplyToId")),
        "conversation_id": _str(tweet.get("conversationId")),
        "quoted_tweet_id": _nested_id(tweet, "quoted_tweet"),
        "retweeted_tweet_id": _nested_id(tweet, "retweeted_tweet"),
        "like_count": tweet.get("likeCount"),
        "retweet_count": tweet.get("retweetCount"),
        "reply_count": tweet.get("replyCount"),
        "quote_count": tweet.get("quoteCount"),
        "view_count": tweet.get("viewCount"),
        "bookmark_count": tweet.get("bookmarkCount"),
        # полный ответ API: медиа, ссылки, хэштеги и вложенные твиты разберём при анализе
        "raw": json.dumps(tweet, ensure_ascii=False),
        "received_at": datetime.now(timezone.utc).isoformat(),
    }


class Storage:
    def __init__(self, path: Path, database_url: str | None = None):
        self.database_url = database_url
        self.tweets_table = "twitter.tweets" if database_url else "tweets"
        self.history_table = "twitter.history_state" if database_url else "history_state"
        if database_url:
            self.conn = psycopg.connect(database_url, autocommit=True, connect_timeout=5)
            try:
                with self.conn.transaction():
                    self.conn.execute("SELECT pg_advisory_xact_lock(hashtext('trading_platform.twitter'))")
                    self.conn.execute(POSTGRES_SCHEMA)
            except BaseException:
                self.conn.close()
                raise
            return

        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def _execute(self, sql, params):
        if not self.database_url:
            return self.conn.execute(sql, params)
        sql = sql.replace("?", "%s")
        if not self.conn.closed:
            try:
                return self.conn.execute(sql, params)
            except psycopg.OperationalError:
                if not self.conn.broken:
                    raise
        # Inserts and cursor updates can be retried after a connection loss.
        self.conn = psycopg.connect(self.database_url, autocommit=True, connect_timeout=5)
        return self.conn.execute(sql, params)

    def save(self, row: dict) -> bool:
        """Сохраняет твит. False, если он уже был в базе."""
        placeholders = ", ".join("?" for _ in COLUMNS)
        values = [row[c] for c in COLUMNS]
        if self.database_url:
            values = [value.replace("\x00", "\ufffd") if isinstance(value, str) else value for value in values]
        cur = self._execute(
            f"INSERT INTO {self.tweets_table} ({', '.join(COLUMNS)}) VALUES ({placeholders})"
            " ON CONFLICT (tweet_id) DO NOTHING",
            values,
        )
        if not self.database_url:
            self.conn.commit()
        return cur.rowcount == 1

    def newest_created_at(self, account: str) -> datetime | None:
        (value,) = self._execute(
            f"SELECT MAX(created_at) FROM {self.tweets_table} WHERE account = ?", (account,)
        ).fetchone()
        return _stored_datetime(value)

    def history_state(self, account: str) -> dict:
        """Состояние загрузки истории. Если его нет — начинаем от самого старого
        сохранённого твита, а для пустого аккаунта — с самого нового."""
        row = self._execute(
            f"SELECT cursor_time, empty_pages, exhausted FROM {self.history_table} WHERE account = ?", (account,)
        ).fetchone()
        if row is None:
            (oldest,) = self._execute(
                f"SELECT MIN(created_at) FROM {self.tweets_table} WHERE account = ?", (account,)
            ).fetchone()
            row = (oldest, 0, 0)
        cursor_time, empty_pages, exhausted = row
        return {
            "cursor_time": _stored_datetime(cursor_time),
            "empty_pages": empty_pages,
            "exhausted": bool(exhausted),
        }

    def set_history_state(self, account: str, state: dict) -> None:
        cursor_time = state["cursor_time"].isoformat() if state["cursor_time"] else None
        self._execute(
            f"INSERT INTO {self.history_table} (account, cursor_time, empty_pages, exhausted, updated_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (account) DO UPDATE SET"
            " cursor_time = EXCLUDED.cursor_time, empty_pages = EXCLUDED.empty_pages,"
            " exhausted = EXCLUDED.exhausted, updated_at = EXCLUDED.updated_at",
            (account, cursor_time, state["empty_pages"], int(state["exhausted"]),
             datetime.now(timezone.utc).isoformat()),
        )
        if not self.database_url:
            self.conn.commit()

    def count(self, account: str) -> int:
        (value,) = self._execute(
            f"SELECT COUNT(*) FROM {self.tweets_table} WHERE account = ?", (account,)
        ).fetchone()
        return value

    def close(self):
        self.conn.close()
