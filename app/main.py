"""HTTP API и страницы сервиса онлайн-записи."""

import hmac
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import available_timezones

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import Connection, DataError
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from . import auth, config, db, schedule, webhooks

STATIC = Path(__file__).parent / "static"
TIMEZONES = available_timezones()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    sender = None if config.SERVERLESS else webhooks.start()
    yield
    if sender:
        webhooks.stop(sender)


app = FastAPI(title="Онлайн-запись", lifespan=lifespan)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Phone = Annotated[str, Field(max_length=40), AfterValidator(auth.normalize_phone)]
User = Annotated[dict, Depends(auth.current_user)]


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
    """Одна понятная строка вместо списка ошибок pydantic."""
    first = error.errors()[0]
    if first["type"] == "value_error":
        text = str(first["ctx"]["error"])
    else:
        labels = {"first_name": "имя", "last_name": "фамилию", "phone": "номер телефона"}
        field = next((labels[p] for p in first["loc"] if p in labels), "введённые данные")
        text = f"Проверьте {field}"
    return JSONResponse({"detail": text}, status_code=422)


@app.exception_handler(DataError)
async def data_error(_: Request, error: DataError) -> JSONResponse:
    """PostgreSQL не принял значение, например строку с нулевым символом."""
    return JSONResponse({"detail": "Проверьте введённые данные"}, status_code=422)


# --- Вход ---------------------------------------------------------------------------


class CodeRequest(BaseModel):
    phone: Phone


class VerifyRequest(BaseModel):
    phone: Phone
    code: str = Field(max_length=10)
    first_name: Name | None = None
    last_name: Name | None = None
    # Заполняется только при регистрации администратора.
    as_admin: bool = False
    business_name: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=200)
    ] = ""
    timezone: str = "Europe/Moscow"


def profile(conn: Connection, user: dict) -> dict:
    is_admin = conn.execute(
        "SELECT 1 FROM calendars WHERE owner_id = %s", (user["id"],)
    ).fetchone()
    return {
        "first_name": user["first_name"],
        "last_name": user["last_name"],
        "phone": user["phone"],
        "is_admin": bool(is_admin),
    }


@app.post("/api/auth/code", status_code=204)
def request_code(data: CodeRequest) -> None:
    auth.issue_code(data.phone)


@app.post("/api/auth/verify")
def verify(data: VerifyRequest, request: Request, response: Response) -> dict:
    auth.check_code(data.phone, data.code)
    has_name = bool(data.first_name and data.last_name)
    if data.as_admin and not has_name:
        raise HTTPException(422, "Укажите имя и фамилию")
    with db.transaction() as conn:
        find = "SELECT * FROM users WHERE phone = %s FOR UPDATE"
        user = conn.execute(find, (data.phone,)).fetchone()
        if user is None:
            if not has_name:
                raise HTTPException(404, "Этот номер ещё не зарегистрирован")
            conn.execute(
                "INSERT INTO users (phone, first_name, last_name) VALUES (%s, %s, %s)"
                " ON CONFLICT (phone) DO NOTHING",
                (data.phone, data.first_name, data.last_name),
            )
            user = conn.execute(find, (data.phone,)).fetchone()
        already_admin = profile(conn, user)["is_admin"]
        if data.as_admin and not already_admin:
            # Клиент мог раньше записаться под другим именем: берём имя из регистрации.
            conn.execute(
                "UPDATE users SET first_name = %s, last_name = %s WHERE id = %s",
                (data.first_name, data.last_name, user["id"]),
            )
            zone = data.timezone if data.timezone in TIMEZONES else "Europe/Moscow"
            conn.execute(
                "INSERT INTO calendars (owner_id, business_name, timezone) VALUES (%s, %s, %s)",
                (user["id"], data.business_name, zone),
            )
            user = conn.execute(find, (data.phone,)).fetchone()
        conn.execute("DELETE FROM login_codes WHERE phone = %s", (data.phone,))
        auth.open_session(conn, request, response, user["id"])
        return profile(conn, user) | {"already_admin": already_admin}


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    auth.close_session(request, response)


@app.get("/api/me")
def me(request: Request) -> dict | None:
    user = auth.optional_user(request)
    if user is None:
        return None
    with db.transaction() as conn:
        return profile(conn, user)


# --- Кабинет администратора ---------------------------------------------------------


class Interval(BaseModel):
    weekday: int = Field(ge=0, le=6)
    start: int = Field(ge=0, le=1440)
    end: int = Field(ge=0, le=1440)


class ScheduleRequest(BaseModel):
    format: Literal["individual", "group"]
    capacity: int = Field(default=1, ge=1, le=1000)
    timezone: str
    hours: list[Interval] = Field(max_length=100)

    @model_validator(mode="after")
    def check(self) -> "ScheduleRequest":
        if self.timezone not in TIMEZONES:
            raise ValueError("Неизвестный часовой пояс")
        if not self.hours:
            raise ValueError("Отметьте хотя бы один рабочий день")
        if self.format == "individual":
            self.capacity = 1
        elif self.capacity < 2:
            raise ValueError("В группе должно быть не меньше двух мест")
        previous = None
        for item in sorted(self.hours, key=lambda i: (i.weekday, i.start)):
            if item.end - item.start < config.SLOT_MINUTES:
                raise ValueError("Рабочий промежуток должен быть не короче 60 минут")
            if previous and previous.weekday == item.weekday and item.start < previous.end:
                raise ValueError("Рабочие промежутки одного дня пересекаются")
            previous = item
        return self


def own_calendar(conn: Connection, user: dict, lock: bool = False) -> dict:
    query = "SELECT * FROM calendars WHERE owner_id = %s" + (" FOR UPDATE" if lock else "")
    row = conn.execute(query, (user["id"],)).fetchone()
    if row is None:
        raise HTTPException(403, "Этот номер не зарегистрирован как администратор")
    return row


@app.get("/api/admin")
def admin(user: User) -> dict:
    if config.SERVERLESS:
        webhooks.wake()  # фонового потока нет: повторяем неудачные отправки при открытии кабинета
    with db.transaction() as conn:
        calendar = own_calendar(conn, user)
        hours = conn.execute(
            "SELECT weekday, start_minute AS start, end_minute AS \"end\" FROM working_hours"
            " WHERE calendar_id = %s ORDER BY weekday, start_minute",
            (calendar["id"],),
        ).fetchall()
        bookings = conn.execute(
            "SELECT b.id, b.first_name, b.last_name, b.starts_at, u.phone"
            " FROM bookings b JOIN users u ON u.id = b.client_id"
            " WHERE b.calendar_id = %s AND b.cancelled_at IS NULL AND b.starts_at > %s"
            " ORDER BY b.starts_at, b.id",
            (calendar["id"], int(time.time()) - schedule.SLOT_SECONDS),
        ).fetchall()
        events = conn.execute(
            "SELECT e.event, e.payload, e.status, e.attempts, e.last_result, e.created_at,"
            " r.received_at IS NOT NULL AS received_by_mock"
            " FROM webhook_events e JOIN bookings b ON b.id = e.booking_id"
            " LEFT JOIN mock_received r ON r.event_id = e.id"
            " WHERE b.calendar_id = %s ORDER BY e.seq DESC LIMIT 20",
            (calendar["id"],),
        ).fetchall()
        return {
            "slug": calendar["slug"],
            "business_name": calendar["business_name"],
            "timezone": calendar["timezone"],
            "format": calendar["format"],
            "capacity": calendar["capacity"],
            "hours": [dict(row) for row in hours],
            "bookings": [dict(row) for row in bookings],
            "events": [dict(row) | {"payload": json.loads(row["payload"])} for row in events],
        }


@app.put("/api/admin/schedule")
def save_schedule(data: ScheduleRequest, user: User) -> dict:
    now = int(time.time())
    with db.transaction() as conn:
        calendar = own_calendar(conn, user, lock=True)
        slug = calendar["slug"] or secrets.token_hex(5)
        conn.execute(
            "UPDATE calendars SET slug = %s, timezone = %s, format = %s, capacity = %s"
            " WHERE id = %s",
            (slug, data.timezone, data.format, data.capacity, calendar["id"]),
        )
        conn.execute("DELETE FROM working_hours WHERE calendar_id = %s", (calendar["id"],))
        conn.cursor().executemany(
            "INSERT INTO working_hours VALUES (%s, %s, %s, %s)",
            [(calendar["id"], i.weekday, i.start, i.end) for i in data.hours],
        )
        # Прежние записи не отменяем, но говорим администратору, если они выпали из расписания.
        available = schedule.slots(conn, own_calendar(conn, user), now)
        booked = schedule.active_starts(conn, calendar["id"], now)
        outside = sum(start > now and start not in available for start in booked)
        return {"slug": slug, "bookings_outside_schedule": outside}


# --- Календарь для клиента ----------------------------------------------------------


class BookingRequest(BaseModel):
    starts_at: int
    first_name: Name
    last_name: Name


def public_calendar(conn: Connection, slug: str, lock: bool = False) -> dict:
    row = conn.execute(
        "SELECT c.*, u.first_name, u.last_name FROM calendars c"
        " JOIN users u ON u.id = c.owner_id WHERE c.slug = %s"
        + (" FOR UPDATE OF c" if lock else ""),
        (slug,),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Календарь не найден")
    return row


@app.get("/api/calendars/{slug}")
def show_calendar(slug: str) -> dict:
    now = int(time.time())
    with db.transaction() as conn:
        calendar = public_calendar(conn, slug)
        available = schedule.slots(conn, calendar, now)
        booked = schedule.active_starts(conn, calendar["id"], now)
        return {
            "business_name": calendar["business_name"],
            "admin_name": f"{calendar['first_name']} {calendar['last_name']}",
            "timezone": calendar["timezone"],
            "format": calendar["format"],
            "capacity": calendar["capacity"],
            "slots": [
                {
                    "starts_at": start,
                    "date": local.strftime("%Y-%m-%d"),
                    "time": local.strftime("%H:%M"),
                    "free": max(0, calendar["capacity"] - schedule.taken(booked, start)),
                }
                for start, local in sorted(available.items())
            ],
        }


@app.post("/api/calendars/{slug}/bookings", status_code=201)
def book(slug: str, data: BookingRequest, user: User) -> dict:
    now = int(time.time())
    # Строка календаря заблокирована до конца транзакции. Одновременные записи в один
    # календарь проверяют места по очереди, поэтому лишний участник не пройдёт.
    with db.transaction() as conn:
        calendar = public_calendar(conn, slug, lock=True)
        if data.starts_at not in schedule.slots(conn, calendar, now):
            raise HTTPException(409, "Это время недоступно. Выберите другое")
        duplicate = conn.execute(
            "SELECT 1 FROM bookings WHERE calendar_id = %s AND client_id = %s"
            " AND cancelled_at IS NULL AND starts_at > %s AND starts_at < %s",
            (
                calendar["id"],
                user["id"],
                data.starts_at - schedule.SLOT_SECONDS,
                data.starts_at + schedule.SLOT_SECONDS,
            ),
        ).fetchone()
        if duplicate:
            raise HTTPException(409, "Вы уже записаны на это время")
        booked = schedule.active_starts(conn, calendar["id"], now)
        if schedule.taken(booked, data.starts_at) >= calendar["capacity"]:
            raise HTTPException(409, "Свободных мест на это время не осталось. Выберите другое")
        booking_id = conn.execute(
            "INSERT INTO bookings"
            " (calendar_id, client_id, first_name, last_name, starts_at, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (calendar["id"], user["id"], data.first_name, data.last_name, data.starts_at, now),
        ).fetchone()["id"]
        webhooks.enqueue(conn, "booking.created", booking_id, now)
    webhooks.wake()
    return {"id": booking_id}


# --- Кабинет клиента ----------------------------------------------------------------


@app.get("/api/my/bookings")
def my_bookings(user: User) -> list[dict]:
    now = int(time.time())
    with db.transaction() as conn:
        rows = conn.execute(
            "SELECT b.id, b.starts_at, b.cancelled_at, c.slug, c.business_name, c.timezone,"
            " o.first_name || ' ' || o.last_name AS admin_name"
            " FROM bookings b JOIN calendars c ON c.id = b.calendar_id"
            " JOIN users o ON o.id = c.owner_id WHERE b.client_id = %s ORDER BY b.starts_at",
            (user["id"],),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        if item.pop("cancelled_at"):
            item["status"] = "cancelled"
        else:
            item["status"] = "active" if row["starts_at"] > now else "past"
        result.append(item)
    return result


@app.post("/api/my/bookings/{booking_id}/cancel", status_code=204)
def cancel(booking_id: Annotated[int, PathParam(ge=1, le=2**63 - 1)], user: User) -> None:
    now = int(time.time())
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM bookings WHERE id = %s AND client_id = %s FOR UPDATE",
            (booking_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Запись не найдена")
        if row["cancelled_at"]:
            return
        if row["starts_at"] <= now:
            raise HTTPException(409, "Запись уже началась, отменить её нельзя")
        conn.execute("UPDATE bookings SET cancelled_at = %s WHERE id = %s", (now, booking_id))
        webhooks.enqueue(conn, "booking.cancelled", booking_id, now)
    webhooks.wake()


# --- Повтор отправки по расписанию (vercel.json) --------------------------------------


@app.get("/api/cron/webhooks", include_in_schema=False)
def cron_webhooks(request: Request) -> dict:
    expected = f"Bearer {config.CRON_SECRET}"
    given = request.headers.get("Authorization", "")
    if not config.CRON_SECRET or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(401, "Нет доступа")
    return {"attempts": webhooks.deliver_due(limit=20)}


# --- Имитация внешней системы -------------------------------------------------------


async def raw_body(request: Request) -> bytes:
    return await request.body()


@app.post("/mock/webhook")
def mock_webhook(request: Request, body: Annotated[bytes, Depends(raw_body)]) -> dict:
    signature = request.headers.get("X-Webhook-Signature", "")
    if not hmac.compare_digest(signature.encode(), webhooks.sign(body).encode()):
        raise HTTPException(401, "Неверная подпись")
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO mock_received VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (json.loads(body)["id"], body.decode(), int(time.time())),
        )
    return {"received": True}


# --- Страницы -----------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def index_page() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/admin", include_in_schema=False)
def admin_page() -> FileResponse:
    return FileResponse(STATIC / "admin.html")


@app.get("/my", include_in_schema=False)
def my_page() -> FileResponse:
    return FileResponse(STATIC / "my.html")


@app.get("/c/{slug}", include_in_schema=False)
def calendar_page(slug: str) -> FileResponse:
    return FileResponse(STATIC / "calendar.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
