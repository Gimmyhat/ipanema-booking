"""Отправка событий во внешнюю систему.

Событие попадает в таблицу webhook_events в одной транзакции с записью клиента и
отправляется фоновым потоком, а на Vercel — сразу после сохранения записи. Сбой внешней
системы не мешает записаться, а перезапуск сервиса не теряет событие. Повторная доставка
возможна: получатель отличает её по id.
"""

import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from psycopg import Connection

from . import config, db

log = logging.getLogger("uvicorn.error")

RETRY_DELAYS = [5, 30, 120, 600, 3600]  # секунды; после последней попытки — failed
TIMEOUT = 5
LEASE = 60  # на это время попытка закреплена за одним отправителем



class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """При перенаправлении urllib меняет POST на GET без тела, и событие терялось бы молча."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)
_wake = threading.Event()
_stop = threading.Event()


def enqueue(conn: Connection, event: str, booking_id: int, now: int) -> None:
    row = conn.execute(
        "SELECT b.*, u.phone, c.slug, c.business_name, c.timezone, c.format,"
        " o.first_name AS admin_first_name, o.last_name AS admin_last_name"
        " FROM bookings b JOIN users u ON u.id = b.client_id"
        " JOIN calendars c ON c.id = b.calendar_id JOIN users o ON o.id = c.owner_id"
        " WHERE b.id = %s",
        (booking_id,),
    ).fetchone()
    tz = ZoneInfo(row["timezone"])
    starts = datetime.fromtimestamp(row["starts_at"], tz)
    ends = datetime.fromtimestamp(row["starts_at"] + config.SLOT_MINUTES * 60, tz)
    event_id = str(uuid.uuid4())
    payload = {
        "id": event_id,
        "event": event,
        "created_at": datetime.fromtimestamp(now, tz).isoformat(),
        "booking": {
            "id": booking_id,
            "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "format": row["format"],
        },
        "client": {
            "first_name": row["first_name"],
            "last_name": row["last_name"],
            "phone": row["phone"],
        },
        "calendar": {
            "slug": row["slug"],
            "business_name": row["business_name"],
            "admin": f"{row['admin_first_name']} {row['admin_last_name']}",
        },
    }
    conn.execute(
        "INSERT INTO webhook_events (id, booking_id, event, payload, next_attempt_at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (event_id, booking_id, event, json.dumps(payload, ensure_ascii=False), now, now),
    )


def sign(body: bytes) -> str:
    return hmac.new(config.WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


def _send(event_id: str, body: bytes) -> tuple[bool, str]:
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Id": event_id,
        "X-Webhook-Signature": sign(body),
    }
    try:
        request = urllib.request.Request(config.WEBHOOK_URL, data=body, headers=headers)
        with _opener.open(request, timeout=TIMEOUT) as response:
            return True, f"HTTP {response.status}"
    except urllib.error.HTTPError as error:
        return False, f"HTTP {error.code}"
    except Exception as error:  # сеть, TLS, тайм-аут, неверный адрес: всё это повод повторить
        return False, str(error)[:200]


def deliver_due(limit: int = 5) -> int:
    """Отправить события, время которых подошло. Возвращает число попыток."""
    now = int(time.time())
    with db.transaction() as conn:
        due = conn.execute(
            # Отмена ждёт, пока доставлено создание той же записи: порядок событий сохраняется.
            "SELECT * FROM webhook_events e WHERE status = 'pending' AND next_attempt_at <= %s"
            " AND NOT EXISTS (SELECT 1 FROM webhook_events p WHERE p.booking_id = e.booking_id"
            " AND p.status = 'pending' AND p.seq < e.seq)"
            # Новые — первыми: на Vercel накопленные повторы не задержат свежую запись.
            " ORDER BY next_attempt_at DESC, seq DESC LIMIT %s FOR UPDATE SKIP LOCKED",
            (now, limit),
        ).fetchall()
        conn.execute(
            "UPDATE webhook_events SET next_attempt_at = %s WHERE id = ANY(%s)",
            (now + LEASE, [row["id"] for row in due]),
        )
    for row in due:
        ok, result = _send(row["id"], row["payload"].encode())
        attempts = row["attempts"] + 1
        if ok:
            status, delay = "delivered", 0
        elif attempts <= len(RETRY_DELAYS):
            status, delay = "pending", RETRY_DELAYS[attempts - 1]
        else:
            status, delay = "failed", 0
        with db.transaction() as conn:
            conn.execute(
                "UPDATE webhook_events SET status = %s, attempts = %s, next_attempt_at = %s,"
                " last_result = %s WHERE id = %s",
                (status, attempts, int(time.time()) + delay, result, row["id"]),
            )
        if not ok:
            log.warning("Webhook %s: попытка %s не удалась: %s", row["id"], attempts, result)
    return len(due)


def wake() -> None:
    """Отправить новые события, не дожидаясь расписания.

    На обычном сервере будит фоновый поток. На Vercel отправляет сразу, до ответа
    клиенту: запись к этому моменту уже сохранена, и сбой отправки её не отменит.
    """
    if not config.SERVERLESS:
        _wake.set()
        return
    try:
        deliver_due(limit=2)
    except Exception:
        log.exception("Ошибка отправки webhook")


def _run() -> None:
    while not _stop.is_set():
        _wake.clear()
        try:
            busy = deliver_due() > 0
        except Exception:
            log.exception("Ошибка отправителя webhook")
            busy = False
        if not busy:
            _wake.wait(timeout=2)


def start() -> threading.Thread:
    _stop.clear()
    thread = threading.Thread(target=_run, name="webhooks", daemon=True)
    thread.start()
    return thread


def stop(thread: threading.Thread) -> None:
    _stop.set()
    _wake.set()
    thread.join(timeout=TIMEOUT + 1)
