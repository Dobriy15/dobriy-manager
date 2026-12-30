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
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///data/dobriy.db")
OWNER_IDS = {int(item) for item in _split(os.getenv("OWNER_IDS", ""))}
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Europe/Warsaw"))
METRICS_PORT = int(os.getenv("METRICS_PORT", "9100"))
SUPPORT_CONTACT = os.getenv("SUPPORT_CONTACT", "").strip()

DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_PATH = DATA_DIR / "bot.log"

APPROVE_DELAY_CHOICES = (0, 60, 180, 300, 600)
APPROVE_ATTEMPTS = 5
APPROVE_RETRY_SECONDS = 10

FLOOD_MESSAGES = 5
FLOOD_SECONDS = 10
REPEAT_LIMIT = 3
REPEAT_SECONDS = 60
VIOLATIONS_BEFORE_MUTE = 3
VIOLATION_SECONDS = 3600
MUTE_STEPS = (600, 3600, 86400)
STRIKE_SECONDS = 86400
ADMIN_CACHE_SECONDS = 600

CAPTCHA_SECONDS = 120
RAID_JOINS = 10
RAID_WINDOW = 60
RAID_LOCK_SECONDS = 600
REF_TRIAL_BONUS_DAYS = 7
REF_REWARD_DAYS = 30
POST_CHECK_SECONDS = 20
POST_BUTTON_MAX = 64
DIGEST_WEEKDAY = 0
DIGEST_HOUR = 10

RULES_MAX_LENGTH = 200
WELCOME_MAX_LENGTH = 1000
BUTTONS_MAX = 3
WELCOME_TTL = 120
WELCOME_BATCH_SECONDS = 60
WELCOME_BATCH_SIZE = 10

WATCHDOG_INTERVAL = 60
WATCHDOG_FAILURES = 5

LANGUAGES = ("ru", "uk", "en", "es", "de", "fr", "it")
DEFAULT_LANGUAGE = "en"

DEFAULT_SETTINGS = {
    "lang": DEFAULT_LANGUAGE,
    "bot_enabled": "1",
    "auto_approve": "1",
    "approve_delay": "180",
    "welcome": "1",
    "welcome_text": "",
    "video_note": "",
    "buttons": "[]",
    "moderation": "1",
    "mod_links": "1",
    "mod_forwards": "1",
    "mod_stopwords": "1",
    "mod_flood": "1",
    "mod_channels": "1",
    "mod_mute": "1",
    "allowed_links": "[]",
    "group_welcome": "0",
    "rules": "",
    "captcha": "0",
    "digest": "1",
    "digest_week": "",
    "antiraid": "1",
    "raid_until": "0",
    "raid_permissions": "",
    "announce_post": "",
}

DAY = 86400
TRIAL_DAYS = 7
SUBSCRIPTION_PERIOD = 30 * DAY
PLANS = {
    "m1": {"stars": 1580, "days": 30, "recurring": True},
    "m6": {"stars": 8050, "days": 183, "recurring": False},
    "m12": {"stars": 14200, "days": 365, "recurring": False},
}
REMIND_DAYS = (3, 1)
REMIND_INTERVAL = 3600
STAR_USD = 0.013

CHANNEL_RIGHTS = "invite_users+post_messages+edit_messages"
GROUP_RIGHTS = "delete_messages+restrict_members+invite_users+pin_messages"


def local_now() -> datetime:
    return datetime.now(TIMEZONE)
