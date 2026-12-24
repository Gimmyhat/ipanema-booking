"""Вход по номеру телефона и коду."""

import hashlib
import hmac
import re
import secrets
import time

from fastapi import HTTPException, Request, Response

from . import config, db

COOKIE = "session"
SESSION_SECONDS = 30 * 24 * 3600
CODE_SECONDS = 10 * 60
MAX_ATTEMPTS = 5


def normalize_phone(raw: str) -> str:
    """Привести номер к виду +79991234567: по нему узнаём человека."""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("89"):
        digits = "7" + digits[1:]  # +89… тоже: кода страны 89 нет
    elif not raw.strip().startswith("+"):
        if len(digits) == 10:
            # Первая 7 или 8 означает, что в номере пропущена цифра.
            digits = "" if digits[0] in "78" else "7" + digits
        elif len(digits) == 11 and digits.startswith("8"):
            digits = "7" + digits[1:]
    if not 10 <= len(digits) <= 15 or (digits.startswith("7") and len(digits) != 11):
        raise ValueError("Проверьте номер телефона, например +7 999 123-45-67")
    return "+" + digits


def issue_code(phone: str) -> None:
    """Создать код. Здесь подключается SMS-провайдер; в прототипе код всегда тестовый."""
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO login_codes (phone, code, expires_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (phone) DO UPDATE"
            " SET code = excluded.code, expires_at = excluded.expires_at, attempts = 0",
            (phone, config.TEST_CODE, int(time.time()) + CODE_SECONDS),
        )


def check_code(phone: str, code: str) -> None:
    """Проверить код. Неудачная попытка сохраняется, поэтому транзакция своя."""
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM login_codes WHERE phone = %s FOR UPDATE", (phone,)
        ).fetchone()
        alive = row and row["expires_at"] > time.time() and row["attempts"] < MAX_ATTEMPTS
        matches = alive and hmac.compare_digest(row["code"].encode(), code.strip().encode())
        if alive and not matches:
            conn.execute(
                "UPDATE login_codes SET attempts = attempts + 1 WHERE phone = %s", (phone,)
            )
    if not alive:
        raise HTTPException(400, "Код больше не действует. Запросите новый")
    if not matches:
        raise HTTPException(400, "Неверный код")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(conn, request: Request, response: Response, user_id: int) -> None:
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at <= %s", (now,))
    conn.execute(
        "INSERT INTO sessions VALUES (%s, %s, %s)", (_hash(token), user_id, now + SESSION_SECONDS)
    )
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )


def close_session(request: Request, response: Response) -> None:
    with db.transaction() as conn:
        conn.execute(
            "DELETE FROM sessions WHERE token_hash = %s", (_hash(request.cookies.get(COOKIE, "")),)
        )
    response.delete_cookie(COOKIE)


def optional_user(request: Request):
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    with db.transaction() as conn:
        return conn.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token_hash = %s AND s.expires_at > %s",
            (_hash(token), int(time.time())),
        ).fetchone()


def current_user(request: Request):
    user = optional_user(request)
    if user is None:
        raise HTTPException(401, "Войдите по номеру телефона")
    return user
