"""Настройки из окружения. Значения по умолчанию рассчитаны на локальный показ."""

import os

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8080"))
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://booking:booking@localhost:5433/booking"
)

# Vercel замораживает процесс между запросами, поэтому фоновый поток там не работает.
SERVERLESS = bool(os.getenv("VERCEL"))

# Тестовый код из задания. С настоящим SMS-провайдером код станет случайным.
TEST_CODE = "0000"

# По умолчанию события уходят во встроенную имитацию внешней системы.
if os.getenv("VERCEL_PROJECT_PRODUCTION_URL"):
    _BASE_URL = f"https://{os.environ['VERCEL_PROJECT_PRODUCTION_URL']}"
else:
    _BASE_URL = f"http://{'127.0.0.1' if HOST == '0.0.0.0' else HOST}:{PORT}"
WEBHOOK_URL = os.getenv("WEBHOOK_URL") or f"{_BASE_URL}/mock/webhook"
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "demo-secret")
CRON_SECRET = os.getenv("CRON_SECRET", "")

SLOT_MINUTES = 60
HORIZON_DAYS = 30
