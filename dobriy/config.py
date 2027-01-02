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
TWITCH_CLIENT_ID = os.getenv("TWITCH_CLIENT_ID", "").strip()
TWITCH_CLIENT_SECRET = os.getenv("TWITCH_CLIENT_SECRET", "").strip()
KICK_CLIENT_ID = os.getenv("KICK_CLIENT_ID", "").strip()
KICK_CLIENT_SECRET = os.getenv("KICK_CLIENT_SECRET", "").strip()
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
TOKEN_KEY = os.getenv("TOKEN_KEY", "").strip()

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
LIVE_CHECK_SECONDS = 60
OFFLINE_CONFIRMATIONS = 2
SESSION_RESUME_SECONDS = 900
SCHEDULE_POST_HOUR = 12
SCHEDULE_REMIND_MINUTES = 15
VIP_CHECK_SECONDS = 6 * 3600
VIP_INVITE_SECONDS = 3600
STREAM_LINKS_MAX = 4
POST_BUTTON_MAX = 64
CHANNEL_TYPES = ("streamer", "blogger", "business", "media", "community", "other")
LINKS_MAX = 50
LINK_NAME_MAX = 32
PAID_PRICE_MAX = 10000
PAID_PERIOD = 30 * 86400
FUNNEL_DELAYS = (0, 3600, 86400, 2 * 86400, 3 * 86400, 7 * 86400, 14 * 86400)
FUNNEL_STEPS_MAX = 7
FUNNEL_CHECK_SECONDS = 60
FUNNEL_BATCH = 100
BROADCAST_CHECK_SECONDS = 10
BROADCAST_BATCH = 100
SUGGEST_DAILY = 5
FEEDS_MAX = 5
FEED_CHECK_SECONDS = 600
FEED_ITEMS_PER_CHECK = 3
FEED_SEEN_MAX = 200
FEED_FAILURES_MAX = 30
FEED_BYTES_MAX = 2_000_000
TEAM_MAX = 10
TEAM_INVITE_SECONDS = 86400
REPEAT_CHOICES = ("", "1d", "7d")
DELETE_AFTER_CHOICES = (0, 3600, 6 * 3600, 86400, 2 * 86400)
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
    "auto_announce": "1",
    "yt_videos": "1",
    "clips_digest": "1",
    "schedule_today": "1",
    "schedule_remind": "1",
    "stream_links": "[]",
    "schedule_sent": "[]",
    "clips_week": "",
    "live_text": "",
    "gw_duration": "1d",
    "channel_type": "",
    "lead_button": "0",
    "suggest": "0",
    "suggest_notify": "1",
    "team_invites": "[]",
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
AFTER_END_DAYS = 3
REMIND_INTERVAL = 3600
STAR_USD = 0.013

CHANNEL_RIGHTS = "invite_users+post_messages+edit_messages+delete_messages"
GROUP_RIGHTS = "delete_messages+restrict_members+invite_users+pin_messages"


def local_now() -> datetime:
    return datetime.now(TIMEZONE)
