import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


TOKEN = _require_env("BOT_TOKEN")
CHANNEL_ID = int(_require_env("CHANNEL_ID"))
ADMIN_IDS = {int(item) for item in _split(os.getenv("ADMIN_IDS", ""))}
KICK_URL = _require_env("KICK_URL")
VIDEO_NOTE_FILE_ID = os.getenv("VIDEO_NOTE_FILE_ID", "").strip()

APPROVE_DELAY = int(os.getenv("APPROVE_DELAY_SECONDS", "180"))
APPROVE_DELAY_CHOICES = (0, 60, 180, 300, 600)
APPROVE_ATTEMPTS = 5
APPROVE_RETRY_SECONDS = 10
WATCHDOG_INTERVAL = 60
WATCHDOG_FAILURES = 5
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Europe/Warsaw"))

GROUP_ID = int(os.getenv("GROUP_ID", "0") or 0) or None
ALLOWED_LINKS = _split(os.getenv("ALLOWED_LINKS", "")) + [KICK_URL]

FLOOD_MESSAGES = int(os.getenv("FLOOD_MESSAGES", "5"))
FLOOD_SECONDS = int(os.getenv("FLOOD_SECONDS", "10"))
REPEAT_LIMIT = 3
REPEAT_SECONDS = 60
VIOLATIONS_BEFORE_MUTE = 3
VIOLATION_SECONDS = 3600
MUTE_STEPS = (600, 3600, 86400)
STRIKE_SECONDS = 86400
ADMIN_CACHE_SECONDS = 600

DEFAULT_STOPWORDS = (
    "заработок",
    "заработать",
    "пассивный доход",
    "доход в день",
    "без вложений",
    "удаленная работа",
    "пиши в лс",
    "пишите в лс",
    "напиши в лс",
    "в лс за",
    "казино",
    "арбитраж трафика",
    "инвестиции",
    "интим",
    "onlyfans",
)

RULES_MAX_LENGTH = 200
DEFAULT_RULES = (
    "1. Ссылки, репосты из других каналов и рекламу публикуют только админы.\n"
    "2. Не флуди и не пиши от имени каналов.\n"
    "3. За нарушения бот удаляет сообщения и даёт мут: 10 минут, час, сутки."
)
WELCOME_TTL = 120
WELCOME_BATCH_SECONDS = 60
WELCOME_BATCH_SIZE = 10

DEFAULT_SETTINGS = {
    "bot_enabled": "1",
    "auto_approve": "1",
    "approve_delay": str(APPROVE_DELAY),
    "welcome": "1",
    "moderation": "1",
    "mod_links": "1",
    "mod_forwards": "1",
    "mod_stopwords": "1",
    "mod_flood": "1",
    "mod_channels": "1",
    "mod_mute": "1",
    "group_welcome": "1",
    "rules": DEFAULT_RULES,
}

DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "bot.db"
LOG_PATH = DATA_DIR / "bot.log"


def local_now() -> datetime:
    return datetime.now(TIMEZONE)
