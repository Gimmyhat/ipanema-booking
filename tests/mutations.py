"""Проверка самих тестов: портим код в одном месте, тесты обязаны упасть.

python tests/mutations.py
"""
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAIN, SCHED, HOOKS, AUTH = "app/main.py", "app/schedule.py", "app/webhooks.py", "app/auth.py"

MUTATIONS = [
    ("нет проверки мест", MAIN,
     'if schedule.taken(booked, data.starts_at) >= calendar["capacity"]:', "if False:"),
    ("нет блокировки календаря", MAIN,
     "calendar = public_calendar(conn, slug, lock=True)", "calendar = public_calendar(conn, slug)"),
    ("отмена не освобождает место", SCHED, "AND cancelled_at IS NULL ", ""),
    ("пересечение не учтено", SCHED,
     "start - SLOT_SECONDS < b < start + SLOT_SECONDS", "b == start"),
    ("порядок событий", HOOKS, "p.seq < e.seq", "false"),
    ("перенаправление", HOOKS, "_opener.open(", "urllib.request.urlopen("),
    ("отмена чужой записи", MAIN,
     "WHERE id = %s AND client_id = %s FOR UPDATE", "WHERE id = %s OR client_id = %s FOR UPDATE"),
    ("видны чужие записи", MAIN,
     "WHERE b.client_id = %s ORDER BY", "WHERE b.client_id >= %s - 1000 ORDER BY"),
    ("нет webhook", MAIN,
     'webhooks.enqueue(conn, "booking.created", booking_id, now)', "pass"),
    ("любой код подходит", AUTH,
     'alive and hmac.compare_digest(row["code"].encode(), code.strip().encode())', "alive"),
    ("запись вне расписания", MAIN,
     "if data.starts_at not in schedule.slots(conn, calendar, now):", "if False:"),
    ("ссылка меняется", MAIN,
     'slug = calendar["slug"] or secrets.token_hex(5)', "slug = secrets.token_hex(5)"),
    ("нет отправки на Vercel", HOOKS, "deliver_due(limit=2)", "pass"),
]


def run(folder):
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "tests/test_app.py"],
        cwd=folder, capture_output=True, text=True, timeout=300,
    )
    return result.returncode, result.stdout + result.stderr


code, output = run(ROOT)
if code:
    sys.exit(output)
print("Без порчи:", output.strip().splitlines()[-1], flush=True)

missed = 0
for name, file, old, new in MUTATIONS:
    source = (ROOT / file).read_text(encoding="utf-8")
    if source.count(old) != 1:
        sys.exit(f"Место порчи «{name}» не найдено в {file}")
    with tempfile.TemporaryDirectory() as folder:
        for part in ("app", "tests"):
            shutil.copytree(ROOT / part, pathlib.Path(folder, part))
        pathlib.Path(folder, file).write_text(source.replace(old, new), encoding="utf-8")
        code, output = run(folder)
    # 1 — упали тесты; любой другой код — сбой самого запуска
    missed += code != 1
    print("поймана   " if code == 1 else "ПРОПУЩЕНА ", name, "|", output.strip().splitlines()[-1],
          flush=True)
print(f"Поймано {len(MUTATIONS) - missed} из {len(MUTATIONS)}")
sys.exit(bool(missed))
