import os
from pathlib import Path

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
APPROVE_ATTEMPTS = 5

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

DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "bot.db"
LOG_PATH = DATA_DIR / "bot.log"
