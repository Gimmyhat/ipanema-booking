"""Расчёт времени записи по недельному расписанию."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from psycopg import Connection

from . import config

SLOT_SECONDS = config.SLOT_MINUTES * 60


def slots(conn: Connection, calendar: dict, now: int) -> dict[int, datetime]:
    """Будущие начала записей: секунды UTC → местное время календаря."""
    tz = ZoneInfo(calendar["timezone"])
    hours = conn.execute(
        "SELECT * FROM working_hours WHERE calendar_id = %s ORDER BY start_minute",
        (calendar["id"],),
    ).fetchall()
    today = datetime.fromtimestamp(now, tz).replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=None
    )
    result: dict[int, datetime] = {}
    for offset in range(config.HORIZON_DAYS):
        day = today + timedelta(days=offset)
        for row in hours:
            if row["weekday"] != day.weekday():
                continue
            last_start = row["end_minute"] - config.SLOT_MINUTES
            for minute in range(row["start_minute"], last_start + 1, config.SLOT_MINUTES):
                wall = day + timedelta(minutes=minute)
                local = wall.replace(tzinfo=tz)
                utc = local.astimezone(timezone.utc)
                # При переводе часов вперёд такого местного времени не существует.
                if utc.astimezone(tz).replace(tzinfo=None) != wall:
                    continue
                start = int(utc.timestamp())
                if start > now:
                    result[start] = local
    return result


def active_starts(conn: Connection, calendar_id: int, now: int) -> list[int]:
    """Начала действующих записей, которые ещё не закончились."""
    rows = conn.execute(
        "SELECT starts_at FROM bookings"
        " WHERE calendar_id = %s AND cancelled_at IS NULL AND starts_at > %s",
        (calendar_id, now - SLOT_SECONDS),
    ).fetchall()
    return [row["starts_at"] for row in rows]


def taken(booked: list[int], start: int) -> int:
    """Наибольшее число одновременных записей в течение часа, который начинается в start.

    Учитываются пересечения: после сдвига расписания с 10:00 на 10:30 прежняя запись
    на 10:00 всё ещё занимает место.
    """
    near = [b for b in booked if start - SLOT_SECONDS < b < start + SLOT_SECONDS]
    moments = [start] + [b for b in near if b > start]
    return max(sum(b <= moment < b + SLOT_SECONDS for b in near) for moment in moments)
