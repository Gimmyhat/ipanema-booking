"""PostgreSQL: схема и транзакции."""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_codes (
    phone TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    expires_at BIGINT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    expires_at BIGINT NOT NULL
);
-- slug пуст, пока администратор не сохранил расписание: ссылка появляется после настройки.
CREATE TABLE IF NOT EXISTS calendars (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id BIGINT NOT NULL UNIQUE REFERENCES users(id),
    slug TEXT UNIQUE,
    business_name TEXT NOT NULL DEFAULT '',
    timezone TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'individual' CHECK (format IN ('individual', 'group')),
    capacity INTEGER NOT NULL DEFAULT 1 CHECK (capacity >= 1),
    CHECK (format = 'group' OR capacity = 1)
);
-- Минуты от начала дня по местному времени календаря; weekday: 0 — понедельник.
CREATE TABLE IF NOT EXISTS working_hours (
    calendar_id BIGINT NOT NULL REFERENCES calendars(id),
    weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_minute INTEGER NOT NULL,
    end_minute INTEGER NOT NULL,
    PRIMARY KEY (calendar_id, weekday, start_minute)
);
-- starts_at — секунды UTC. Имя хранится в записи: его указывают при бронировании.
CREATE TABLE IF NOT EXISTS bookings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    calendar_id BIGINT NOT NULL REFERENCES calendars(id),
    client_id BIGINT NOT NULL REFERENCES users(id),
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    starts_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL,
    cancelled_at BIGINT
);
CREATE INDEX IF NOT EXISTS bookings_by_time ON bookings (calendar_id, starts_at);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_booking_per_client
    ON bookings (calendar_id, client_id, starts_at) WHERE cancelled_at IS NULL;
-- Очередь исходящих событий: строка пишется в одной транзакции с записью клиента.
CREATE TABLE IF NOT EXISTS webhook_events (
    seq BIGINT GENERATED ALWAYS AS IDENTITY,  -- порядок событий
    id TEXT PRIMARY KEY,
    booking_id BIGINT NOT NULL REFERENCES bookings(id),
    event TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at BIGINT NOT NULL,
    created_at BIGINT NOT NULL,
    last_result TEXT
);
-- Что получила встроенная имитация внешней системы.
CREATE TABLE IF NOT EXISTS mock_received (
    event_id TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    received_at BIGINT NOT NULL
);
"""


_ready_for = None  # адрес базы, в которой этот процесс уже создал таблицы


def init() -> None:
    """Создать таблицы. Блокировка нужна, когда одновременно стартует несколько процессов."""
    global _ready_for
    with psycopg.connect(config.DATABASE_URL, prepare_threshold=None) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(715517)")
        conn.execute(SCHEMA)
    _ready_for = config.DATABASE_URL


@contextmanager
def transaction() -> Iterator[psycopg.Connection]:
    """Транзакция на отдельном соединении: успех — COMMIT, исключение — ROLLBACK.

    prepare_threshold=None: пул Neon работает в режиме транзакций и не хранит
    подготовленные запросы между ними.
    """
    if _ready_for != config.DATABASE_URL:
        init()
    with psycopg.connect(
        config.DATABASE_URL, row_factory=dict_row, prepare_threshold=None, connect_timeout=10
    ) as conn:
        yield conn
