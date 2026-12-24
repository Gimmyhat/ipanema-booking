"""Сценарии в настоящем браузере против запущенного сервиса.

python -m pytest tests/e2e --base-url http://localhost:8080
Номера телефонов случайные, поэтому прогон можно повторять на той же базе.
"""
import random
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import expect

DESKTOP, MOBILE = 1440, 375
WEEK = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]
expect.set_options(timeout=15_000)


def phone():
    return f"+79{random.randrange(10**9):09}"


@pytest.fixture
def visit(browser, base_url):
    """Каждый вызов — отдельный посетитель со своими cookie. Ошибок JavaScript быть не должно."""
    if not base_url:
        pytest.skip("укажите адрес сервиса: --base-url http://localhost:8080")
    errors, contexts = [], []

    def new(path="/", width=DESKTOP, timezone="Asia/Irkutsk"):
        context = browser.new_context(
            base_url=base_url, viewport={"width": width, "height": 900},
            timezone_id=timezone, locale="ru-RU")
        contexts.append(context)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.goto(path)
        return page

    yield new
    for context in contexts:
        context.close()
    assert errors == []


def confirm(form, button, code="0000"):
    form.get_by_role("button", name=button, exact=True).click()
    form.get_by_label("Код подтверждения").fill(code)
    form.get_by_role("button", name="Подтвердить").click()


def register(page, number, business=""):
    form = page.locator("#register")
    form.get_by_label("Имя").fill("Анна")
    form.get_by_label("Фамилия").fill("Иванова")
    form.get_by_label("Телефон").fill(number)
    form.get_by_label("Название бизнеса").fill(business)
    confirm(form, "Зарегистрироваться")
    page.wait_for_url(re.compile("/admin"))
    expect(page.locator("#content")).to_be_visible()


def save(page):
    page.get_by_role("button", name="Сохранить").click()
    expect(page.locator("#saved")).to_contain_text("Сохранено")
    return page.locator("#url").get_attribute("href")


def second_day(page, link):
    page.goto(link)
    days = page.locator("#dates button")
    expect(days.first).to_be_visible()
    if days.count() > 1:
        days.nth(1).click()
    else:  # последний рабочий день месяца
        page.get_by_role("button", name="Следующий месяц").click()
        days.first.click()
    return page.locator("#times button").first


def fill_booking(page, name, number):
    page.locator("#times button:enabled").first.click()
    form = page.locator("#booking form")
    form.get_by_label("Имя").fill(name)
    form.get_by_label("Фамилия").fill("Клиентов")
    if number:
        form.get_by_label("Телефон").fill(number)
    return form


def submit_booking(form):
    form.get_by_role("button", name="Записаться").click()
    form.get_by_label("Код подтверждения").fill("0000")
    form.get_by_role("button", name="Подтвердить и записаться").click()


def fits_width(page):
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_whole_story(visit):
    """Два администратора, группа на 2 места, опоздавший клиент, отмена, webhook."""
    admin = visit()
    register(admin, phone(), "Студия танцев")
    expect(admin.locator("#link")).to_be_hidden()  # ссылка появляется после настройки
    admin.get_by_label("Группу").check()
    admin.get_by_label("Мест в группе").fill("2")
    group = save(admin)

    other = visit(width=MOBILE)
    register(other, phone())
    individual = save(other)
    assert individual != group

    ivan, ivan_phone = visit(width=MOBILE), phone()
    expect(second_day(ivan, group)).to_contain_text("2 места")
    late = visit()
    second_day(late, group)
    late_form = fill_booking(late, "Пётр", phone())  # выбрал время, пока места были

    submit_booking(fill_booking(ivan, "Иван", ivan_phone))
    expect(ivan.locator("#done")).to_be_visible()
    maria = visit(timezone="Europe/Moscow")
    second_day(maria, group)
    submit_booking(fill_booking(maria, "Мария", phone()))
    expect(maria.locator("#done")).to_be_visible()

    slot = second_day(maria, group)
    expect(slot).to_be_disabled()
    expect(slot).to_contain_text("Мест нет")
    submit_booking(late_form)
    expect(late.locator("#booking .error")).to_contain_text("Свободных мест")

    # вошедший клиент записывается к другому администратору без телефона и кода
    second_day(ivan, individual)
    fill_booking(ivan, "Иван", None).get_by_role("button", name="Записаться").click()
    expect(ivan.locator("#done")).to_be_visible()
    ivan.goto("/my")
    expect(ivan.locator("#active .item")).to_have_count(2)
    ivan.locator("#active .item", has_text="Студия танцев").get_by_role(
        "button", name="Отменить").click()
    expect(ivan.locator("#active .item")).to_have_count(1)
    expect(ivan.locator("#other")).to_contain_text("Отменена")
    expect(second_day(maria, group)).to_contain_text("1 место")

    events = admin.locator("#events .item")
    admin.wait_for_timeout(2000)
    admin.reload()
    expect(admin.locator("#bookings")).to_contain_text("Мария")
    expect(events).to_have_count(3)  # две записи и отмена
    for i in range(3):
        expect(events.nth(i)).to_contain_text("доставлено (HTTP 200)")

    for page in (admin, other, ivan, maria, late):
        assert fits_width(page)


def test_registration_errors(visit):
    page = visit()
    form = page.locator("#register")
    form.get_by_label("Имя").fill("Олег")
    form.get_by_label("Фамилия").fill("<b>Тестов</b>")
    form.get_by_label("Телефон").fill("12345")
    form.get_by_role("button", name="Зарегистрироваться").click()
    expect(form.locator(".error")).to_contain_text("Проверьте номер")
    form.get_by_label("Телефон").fill(phone())
    confirm(form, "Зарегистрироваться", code="1234")
    expect(form.locator(".error")).to_contain_text("Неверный код")
    form.get_by_label("Код подтверждения").fill("0000")
    form.get_by_role("button", name="Подтвердить").click()
    page.wait_for_url("**/admin")
    client = visit(save(page))
    expect(client.locator("#title")).to_have_text("Олег <b>Тестов</b>")


def test_schedule_with_two_intervals(visit):
    admin = visit()
    register(admin, phone())
    # Единственный рабочий день — завтрашний: сегодня часть времени уже могла пройти.
    tomorrow = WEEK[(datetime.now(ZoneInfo("Asia/Irkutsk")) + timedelta(days=1)).weekday()]
    for name in WEEK:
        admin.get_by_label(name, exact=True).set_checked(name == tomorrow)
    start, end = (admin.get_by_label(f"{tomorrow}: {edge}") for edge in ("начало", "конец"))
    end.select_option("720")
    admin.get_by_label(f"{tomorrow}: добавить часы").click()
    start.nth(1).select_option("840")
    end.nth(1).select_option("930")
    client = visit(save(admin))
    times = client.locator("#times button")
    expect(times).to_have_count(3)
    assert [t[:5] for t in times.all_inner_texts()] == ["10:00", "11:00", "14:00"]

    start.nth(1).select_option("660")
    admin.get_by_role("button", name="Сохранить").click()
    expect(admin.locator("#schedule .error")).to_contain_text("пересекаются")


def test_login_and_access(visit):
    stranger = visit("/admin")
    stranger.wait_for_url(re.compile(r"^https?://[^/]+/$"))

    admin, admin_phone = visit(), phone()
    register(admin, admin_phone, "Студия")
    link = save(admin)
    client, client_phone = visit(link), phone()
    submit_booking(fill_booking(client, "Ира", client_phone))
    expect(client.locator("#done")).to_be_visible()

    def login(number):
        page = visit()
        page.get_by_role("tab", name="Вход").click()
        form = page.locator("#login")
        form.get_by_label("Телефон").fill(number)
        confirm(form, "Войти")
        return page

    again = login(admin_phone.replace("+7", "8"))
    again.wait_for_url("**/admin")
    expect(again.locator("#bookings")).to_contain_text("Ира Клиентов")

    mine = login(client_phone)
    mine.wait_for_url("**/my")
    expect(mine.locator("#active .item")).to_have_count(1)
    mine.goto("/admin")
    expect(mine.locator("#fatal")).to_contain_text("не зарегистрирован как администратор")

    expect(login(phone()).locator("#login .error")).to_contain_text("ещё не зарегистрирован")


def test_expired_session_asks_to_log_in(visit):
    admin = visit()
    register(admin, phone())
    link = save(admin)
    client = visit(link, width=MOBILE)
    submit_booking(fill_booking(client, "Иван", phone()))
    expect(client.locator("#done")).to_be_visible()
    client.goto("/my")
    client.locator("#active .item").wait_for()
    client.context.clear_cookies()
    client.get_by_role("button", name="Отменить").click()
    expect(client.locator("#login")).to_be_visible()
    admin.context.clear_cookies()
    admin.get_by_role("button", name="Сохранить").click()
    expect(admin.locator("#schedule .error")).to_contain_text("Вход истёк")


def test_unknown_link(visit):
    page = visit("/c/net-takogo", width=MOBILE)
    expect(page.locator("#fatal")).to_contain_text("Календарь не найден")
