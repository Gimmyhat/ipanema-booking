import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from app import config, db, schedule, webhooks
from app.auth import normalize_phone
from app.main import app

ALL_WEEK = [{"weekday": d, "start": 600, "end": 780} for d in range(7)]  # 10:00–13:00


@pytest.fixture(autouse=True)
def database(monkeypatch):
    """Каждый тест работает в своей схеме, данные базы не затрагиваются."""
    schema, url = f"test_{uuid.uuid4().hex}", config.DATABASE_URL
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
    monkeypatch.setattr(
        config, "DATABASE_URL", make_conninfo(url, options=f"-csearch_path={schema}"))
    yield
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA {schema} CASCADE")


def client() -> TestClient:
    """Отдельный посетитель со своими cookie. Фоновый отправитель не запускается."""
    return TestClient(app)


def login(phone, **extra):
    c = client()
    assert c.post("/api/auth/code", json={"phone": phone}).status_code == 204
    r = c.post("/api/auth/verify", json={"phone": phone, "code": "0000", **extra})
    assert r.status_code == 200, r.text
    return c


def person(n):
    return login(f"+7900000{n:04}", first_name=f"Имя{n}", last_name="Клиентов")


def admin(phone="+79991112233", business="Студия", **settings):
    c = login(phone, first_name="Анна", last_name="Админова", business_name=business,
              as_admin=True, timezone="Asia/Irkutsk")
    data = {"format": "individual", "timezone": "Asia/Irkutsk", "hours": ALL_WEEK} | settings
    r = c.put("/api/admin/schedule", json=data)
    assert r.status_code == 200, r.text
    return c, r.json()["slug"]


def book(c, slug, start, first="Иван", last="Петров"):
    return c.post(f"/api/calendars/{slug}/bookings",
                  json={"starts_at": start, "first_name": first, "last_name": last})


def slots(slug):
    return client().get(f"/api/calendars/{slug}").json()["slots"]


def free(slug, start):
    return next(s["free"] for s in slots(slug) if s["starts_at"] == start)


# 1. Регистрация администратора


def test_admin_registers_and_logs_in_by_phone():
    login("8 (999) 111-22-33", first_name="Анна", last_name="Админова", as_admin=True)
    again = login("+7 999 111 22 33")
    assert again.get("/api/me").json() == {
        "first_name": "Анна", "last_name": "Админова", "phone": "+79991112233", "is_admin": True}
    assert again.get("/api/admin").json()["business_name"] == ""


@pytest.mark.parametrize("missing", ["first_name", "last_name"])
def test_registration_requires_name(missing):
    c = client()
    c.post("/api/auth/code", json={"phone": "+79991112233"})
    body = {"phone": "+79991112233", "code": "0000", "as_admin": True,
            "first_name": "Анна", "last_name": "Админова"} | {missing: " "}
    assert c.post("/api/auth/verify", json=body).status_code == 422
    assert c.get("/api/me").json() is None


def test_wrong_code_is_rejected_and_attempts_are_limited():
    c = client()
    body = {"phone": "+79991112233", "first_name": "А", "last_name": "Б"}
    assert c.post("/api/auth/verify", json=body | {"code": "0000"}).status_code == 400
    c.post("/api/auth/code", json=body)
    for _ in range(5):
        assert c.post("/api/auth/verify", json=body | {"code": "1111"}).status_code == 400
    assert c.post("/api/auth/verify", json=body | {"code": "0000"}).status_code == 400
    c.post("/api/auth/code", json=body)
    assert c.post("/api/auth/verify", json=body | {"code": "0000"}).status_code == 200


def test_phone_formats():
    same = ("89991234567", "+89991234567", "9991234567", "+7 (999) 123-45-67")
    assert {normalize_phone(p) for p in same} == {"+79991234567"}
    for bad in ("", "123", "+7999123456", "7999123456", "8999123456", "телефон"):
        with pytest.raises(ValueError):
            normalize_phone(bad)


# 2. Расписание


def test_link_appears_after_setup_and_is_unique_and_stable():
    c = login("+79990000001", first_name="А", last_name="Б", as_admin=True)
    assert c.get("/api/admin").json()["slug"] is None
    first, slug = admin("+79990000002")
    _, other = admin("+79990000003")
    assert slug != other
    again = first.put("/api/admin/schedule", json={
        "format": "group", "capacity": 3, "timezone": "Asia/Irkutsk", "hours": ALL_WEEK})
    assert again.json()["slug"] == slug


def test_slots_follow_working_days_hours_and_timezone():
    _, slug = admin(hours=[{"weekday": 0, "start": 600, "end": 750},     # 10:00–12:30
                           {"weekday": 0, "start": 840, "end": 900}])    # 14:00–15:00
    found = slots(slug)
    assert {s["time"] for s in found} == {"10:00", "11:00", "14:00"}
    for s in found:
        local = datetime.fromisoformat(f"{s['date']}T{s['time']}+08:00")
        assert local.weekday() == 0 and local.timestamp() == s["starts_at"] > time.time()


@pytest.mark.parametrize("change", [
    {"hours": []},
    {"hours": [{"weekday": 0, "start": 600, "end": 630}]},
    {"hours": [{"weekday": 0, "start": 600, "end": 720}, {"weekday": 0, "start": 660, "end": 780}]},
    {"format": "group", "capacity": 1},
    {"timezone": "Mars/Base"},
])
def test_invalid_schedule_is_rejected(change):
    c, _ = admin()
    data = {"format": "individual", "timezone": "UTC", "hours": ALL_WEEK} | change
    assert c.put("/api/admin/schedule", json=data).status_code == 422


def test_nonexistent_local_time_is_skipped():
    """В Берлине 28.03.2027 после 01:59 сразу наступает 03:00."""
    _, slug = admin(timezone="Europe/Berlin", hours=[{"weekday": 6, "start": 60, "end": 300}])
    now = int(datetime(2027, 3, 27, 12, tzinfo=UTC).timestamp())
    with db.transaction() as conn:
        cal = conn.execute("SELECT * FROM calendars WHERE slug = %s", (slug,)).fetchone()
        found = schedule.slots(conn, cal, now).values()
    assert [d.hour for d in found if d.day == 28 and d.month == 3] == [1, 3, 4]


# 3. Запись клиента


def test_booking_requires_confirmed_phone():
    _, slug = admin()
    assert book(client(), slug, slots(slug)[0]["starts_at"]).status_code == 401


def test_individual_slot_takes_one_client():
    owner, slug = admin()
    start = slots(slug)[0]["starts_at"]
    assert book(person(1), slug, start).status_code == 201
    assert free(slug, start) == 0
    assert book(person(2), slug, start).status_code == 409
    booking = owner.get("/api/admin").json()["bookings"][0]
    assert (booking["first_name"], booking["last_name"], booking["phone"]) == (
        "Иван", "Петров", "+79000000001")


def test_time_outside_schedule_is_rejected():
    _, slug = admin()
    c, start = person(1), slots(slug)[0]["starts_at"]
    for wrong in (start + 60, start - 7 * 86400, start + 365 * 86400):
        assert book(c, slug, wrong).status_code == 409


def test_same_client_cannot_take_two_places():
    _, slug = admin(format="group", capacity=5)
    c, start = person(1), slots(slug)[0]["starts_at"]
    assert book(c, slug, start).status_code == 201
    assert book(c, slug, start).status_code == 409
    assert free(slug, start) == 4


@pytest.mark.parametrize("capacity", [1, 3])
def test_simultaneous_bookings_never_exceed_capacity(capacity):
    kind = "individual" if capacity == 1 else "group"
    _, slug = admin(format=kind, capacity=capacity)
    start = slots(slug)[0]["starts_at"]
    people = [person(n) for n in range(12)]
    barrier = threading.Barrier(len(people))

    def attempt(c):
        barrier.wait()
        return book(c, slug, start).status_code

    with ThreadPoolExecutor(len(people)) as pool:
        codes = list(pool.map(attempt, people))
    assert sorted(codes) == [201] * capacity + [409] * (len(people) - capacity)


def test_shifted_schedule_does_not_double_book():
    owner, slug = admin()
    start = slots(slug)[0]["starts_at"]
    assert book(person(1), slug, start).status_code == 201
    shifted = [{"weekday": d, "start": 630, "end": 810} for d in range(7)]
    r = owner.put("/api/admin/schedule", json={
        "format": "individual", "timezone": "Asia/Irkutsk", "hours": shifted})
    assert r.json()["bookings_outside_schedule"] == 1
    assert free(slug, start + 1800) == 0
    assert book(person(2), slug, start + 1800).status_code == 409
    assert free(slug, start + 1800 + 3600) == 1


def test_shifted_group_counts_simultaneous_clients():
    """Записи на 10:00 и 11:00 не идут одновременно: на 10:30 одно из двух мест свободно."""
    owner, slug = admin(format="group", capacity=2)
    start = next(s["starts_at"] for s in slots(slug) if s["time"] == "10:00")
    assert book(person(1), slug, start).status_code == 201
    assert book(person(2), slug, start + 3600).status_code == 201
    shifted = [{"weekday": d, "start": 630, "end": 810} for d in range(7)]
    owner.put("/api/admin/schedule", json={
        "format": "group", "capacity": 2, "timezone": "Asia/Irkutsk", "hours": shifted})
    assert free(slug, start + 1800) == 1
    assert book(person(1), slug, start + 1800).status_code == 409  # клиент уже занят в 10:00
    assert book(person(3), slug, start + 1800).status_code == 201
    assert free(slug, start + 1800) == 0


# 4. Кабинет клиента


def test_client_sees_bookings_with_different_admins():
    _, one = admin("+79990000001", "Первая")
    _, two = admin("+79990000002", "Вторая")
    c = person(1)
    for slug in (one, two):
        assert book(c, slug, slots(slug)[0]["starts_at"]).status_code == 201
    mine = login("+79000000001").get("/api/my/bookings").json()  # новый вход по телефону
    assert {b["business_name"] for b in mine} == {"Первая", "Вторая"}
    assert person(2).get("/api/my/bookings").json() == []
    assert client().get("/api/my/bookings").status_code == 401


def test_cancel_frees_place_for_another_client():
    _, slug = admin()
    c, start = person(1), slots(slug)[0]["starts_at"]
    booking = book(c, slug, start).json()["id"]
    assert person(2).post(f"/api/my/bookings/{booking}/cancel").status_code == 404
    assert free(slug, start) == 0
    assert c.post(f"/api/my/bookings/{booking}/cancel").status_code == 204
    assert c.get("/api/my/bookings").json()[0]["status"] == "cancelled"
    assert free(slug, start) == 1
    assert book(person(2), slug, start).status_code == 201


def test_started_booking_cannot_be_cancelled():
    _, slug = admin()
    c = person(1)
    booking = book(c, slug, slots(slug)[0]["starts_at"]).json()["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE bookings SET starts_at = %s", (int(time.time()) - 60,))
    assert c.post(f"/api/my/bookings/{booking}/cancel").status_code == 409


# 5. Webhook


@pytest.fixture
def receiver(monkeypatch):
    """Настоящий HTTP-сервер вместо внешней системы; status можно менять по ходу теста."""
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            server.received.append((dict(self.headers), body))
            self.send_response(server.status)
            if server.status == 302:
                self.send_header("Location", "/elsewhere")
            self.end_headers()

        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.received, server.status = [], 200
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "WEBHOOK_URL", f"http://127.0.0.1:{server.server_port}/")
    yield server
    server.shutdown()
    server.server_close()


def test_webhook_carries_booking(receiver):
    owner, slug = admin()
    start = slots(slug)[0]["starts_at"]
    book(person(1), slug, start)
    assert webhooks.deliver_due() == 1
    headers, body = receiver.received[0]
    data = json.loads(body)
    assert data["event"] == "booking.created"
    assert datetime.fromisoformat(data["booking"]["starts_at"]).timestamp() == start
    assert datetime.fromisoformat(data["booking"]["ends_at"]).timestamp() == start + 3600
    assert data["client"] == {"first_name": "Иван", "last_name": "Петров", "phone": "+79000000001"}
    assert data["calendar"]["slug"] == slug
    assert headers["X-Webhook-Signature"] == webhooks.sign(body)
    assert owner.get("/api/admin").json()["events"][0]["status"] == "delivered"
    assert webhooks.deliver_due() == 0


def test_webhook_failure_keeps_booking_and_retries(receiver):
    owner, slug = admin()
    receiver.status = 500
    assert book(person(1), slug, slots(slug)[0]["starts_at"]).status_code == 201
    webhooks.deliver_due()
    event = owner.get("/api/admin").json()["events"][0]
    assert (event["status"], event["attempts"], event["last_result"]) == ("pending", 1, "HTTP 500")
    receiver.status = 200
    with db.transaction() as conn:
        conn.execute("UPDATE webhook_events SET next_attempt_at = 0")
    webhooks.deliver_due()
    assert owner.get("/api/admin").json()["events"][0]["status"] == "delivered"
    ids = {headers["X-Webhook-Id"] for headers, _ in receiver.received}
    assert len(receiver.received) == 2 and len(ids) == 1


def test_cancellation_never_overtakes_creation(receiver):
    _, slug = admin()
    c = person(1)
    receiver.status = 503
    booking = book(c, slug, slots(slug)[0]["starts_at"]).json()["id"]
    webhooks.deliver_due()
    c.post(f"/api/my/bookings/{booking}/cancel")
    receiver.status = 200
    assert webhooks.deliver_due() == 0  # создание ждёт повтора, отмена — его
    with db.transaction() as conn:
        conn.execute("UPDATE webhook_events SET next_attempt_at = 0")
    webhooks.deliver_due()
    webhooks.deliver_due()
    assert [json.loads(body)["event"] for _, body in receiver.received] == [
        "booking.created", "booking.created", "booking.cancelled"]


@pytest.mark.parametrize("broken", ["redirect", "bad url"])
def test_undelivered_event_is_not_marked_delivered(receiver, monkeypatch, broken):
    owner, slug = admin()
    receiver.status = 302
    if broken == "bad url":
        monkeypatch.setattr(config, "WEBHOOK_URL", "webhook.local/x")
    book(person(1), slug, slots(slug)[0]["starts_at"])
    webhooks.deliver_due()
    event = owner.get("/api/admin").json()["events"][0]
    assert (event["status"], event["attempts"]) == ("pending", 1) and event["last_result"]


def test_serverless_sends_at_once_and_cron_is_protected(receiver, monkeypatch):
    """На Vercel фонового потока нет: событие уходит до ответа, повторы запускает расписание."""
    monkeypatch.setattr(config, "SERVERLESS", True)
    _, slug = admin()
    assert book(person(1), slug, slots(slug)[0]["starts_at"]).status_code == 201
    assert len(receiver.received) == 1
    cron = "/api/cron/webhooks"
    assert client().get(cron, headers={"Authorization": "Bearer "}).status_code == 401
    monkeypatch.setattr(config, "CRON_SECRET", "secret")
    assert client().get(cron).status_code == 401
    assert client().get(cron, headers={"Authorization": "Bearer secret"}).json() == {"attempts": 0}


def test_serverless_sends_new_event_before_old_retries(receiver, monkeypatch):
    _, slug = admin(format="group", capacity=5)
    start = slots(slug)[0]["starts_at"]
    for n in range(1, 4):
        book(person(n), slug, start)
    with db.transaction() as conn:
        conn.execute("UPDATE webhook_events SET next_attempt_at = next_attempt_at - 60")
    monkeypatch.setattr(config, "SERVERLESS", True)
    book(person(9), slug, start)
    sent = [json.loads(body)["client"]["phone"] for _, body in receiver.received]
    assert "+79000000009" in sent


def test_null_character_is_a_client_error():
    _, slug = admin()
    assert book(person(1), slug, slots(slug)[0]["starts_at"], "И\0ван").status_code == 422
    assert client().get("/api/calendars/%00").status_code == 422


def test_mock_receiver_checks_signature():
    body = json.dumps({"id": "e1"}).encode()
    c = client()
    assert c.post("/mock/webhook", content=body).status_code == 401
    ok = c.post("/mock/webhook", content=body, headers={"X-Webhook-Signature": webhooks.sign(body)})
    assert ok.status_code == 200


def test_pages_open():
    _, slug = admin()
    for path in ("/", "/admin", "/my", f"/c/{slug}"):
        page = client().get(path)
        assert page.status_code == 200
        for asset in re.findall(r'"(/static/[^"]+)"', page.text):
            assert client().get(asset).status_code == 200
