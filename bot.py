import asyncio
import logging
import os
import sqlite3
import time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv
from telegram import ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import (
    AIORateLimiter,
    Application,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value


TOKEN = _require_env("BOT_TOKEN")
CHANNEL_ID = int(_require_env("CHANNEL_ID"))
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
KICK_URL = _require_env("KICK_URL")
VIDEO_NOTE_FILE_ID = os.getenv("VIDEO_NOTE_FILE_ID", "").strip()

APPROVE_DELAY = int(os.getenv("APPROVE_DELAY_SECONDS", "180"))
APPROVE_ATTEMPTS = 5

DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "bot.db"
LOG_PATH = DATA_DIR / "bot.log"


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).replace(TOKEN, "<BOT_TOKEN>")


def setup_logging() -> logging.Logger:
    formatter = RedactingFormatter("%(asctime)s | %(levelname)s | %(message)s")
    file_handler = RotatingFileHandler(
        LOG_PATH, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    stream_handler = logging.StreamHandler()
    for handler in (file_handler, stream_handler):
        handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers = [file_handler, stream_handler]

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return logging.getLogger("joinbot")


logger = setup_logging()


class Storage:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS stats ("
            " day TEXT NOT NULL, kind TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,"
            " PRIMARY KEY (day, kind))"
        )
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS pending ("
            " user_id INTEGER PRIMARY KEY, username TEXT, approve_at REAL NOT NULL)"
        )

    def incr(self, kind: str) -> None:
        day = datetime.now().strftime("%Y-%m-%d")
        self.conn.execute(
            "INSERT INTO stats (day, kind, count) VALUES (?, ?, 1)"
            " ON CONFLICT(day, kind) DO UPDATE SET count = count + 1",
            (day, kind),
        )

    def day_count(self, day: str, kind: str) -> int:
        row = self.conn.execute(
            "SELECT count FROM stats WHERE day = ? AND kind = ?", (day, kind)
        ).fetchone()
        return row[0] if row else 0

    def period(self, days: int | None) -> dict[str, int]:
        if days is None:
            rows = self.conn.execute("SELECT kind, SUM(count) FROM stats GROUP BY kind")
        else:
            since = (datetime.now() - timedelta(days=days - 1)).strftime("%Y-%m-%d")
            rows = self.conn.execute(
                "SELECT kind, SUM(count) FROM stats WHERE day >= ? GROUP BY kind", (since,)
            )
        result = {"join": 0, "approved": 0, "left": 0}
        result.update({kind: total for kind, total in rows})
        return result

    def add_pending(self, user_id: int, username: str | None, approve_at: float) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO pending (user_id, username, approve_at) VALUES (?, ?, ?)",
            (user_id, username, approve_at),
        )

    def remove_pending(self, user_id: int) -> None:
        self.conn.execute("DELETE FROM pending WHERE user_id = ?", (user_id,))

    def all_pending(self) -> list[tuple[int, str | None, float]]:
        return self.conn.execute("SELECT user_id, username, approve_at FROM pending").fetchall()

    def pending_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM pending").fetchone()[0]


storage = Storage(DB_PATH)

approve_tasks: dict[int, asyncio.Task] = {}


def build_stats_text(period: str = "overview") -> str:
    today = datetime.now().strftime("%Y-%m-%d")
    delay_text = f"{APPROVE_DELAY // 60} мин" if APPROVE_DELAY >= 60 else f"{APPROVE_DELAY} сек"

    if period == "today":
        s = storage.period(1)
        return (
            f"📅 <b>Сегодня ({today})</b>\n\n"
            f"➕ Заявок подано: <b>{s['join']}</b>\n"
            f"✅ Принято (подписались): <b>{s['approved']}</b>\n"
            f"➖ Вышло из канала: <b>{s['left']}</b>\n"
            f"⏳ Ждут одобрения: <b>{storage.pending_count()}</b>"
        )

    if period == "week":
        s = storage.period(7)
        days = [(datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]

        def lines(kind: str) -> str:
            return "\n".join(f"  {d}: <b>{storage.day_count(d, kind)}</b>" for d in days)

        return (
            f"📆 <b>Неделя</b>\n\n"
            f"➕ Заявок: <b>{s['join']}</b>\n{lines('join')}"
            f"\n\n✅ Принято: <b>{s['approved']}</b>\n{lines('approved')}"
            f"\n\n➖ Выходов: <b>{s['left']}</b>\n{lines('left')}"
        )

    if period == "month":
        s = storage.period(30)
        return (
            f"🗓 <b>Месяц (последние 30 дней)</b>\n\n"
            f"➕ Заявок подано: <b>{s['join']}</b>\n"
            f"✅ Принято (подписались): <b>{s['approved']}</b>\n"
            f"➖ Вышло из канала: <b>{s['left']}</b>"
        )

    t, w, m, a = storage.period(1), storage.period(7), storage.period(30), storage.period(None)

    def block(kind: str) -> str:
        return (
            f"  Сегодня: <b>{t[kind]}</b>\n"
            f"  Неделя: <b>{w[kind]}</b>\n"
            f"  Месяц: <b>{m[kind]}</b>\n"
            f"  Всё время: <b>{a[kind]}</b>"
        )

    return (
        f"📊 <b>Статистика канала</b>\n\n"
        f"<b>Заявки:</b>\n{block('join')}\n\n"
        f"<b>Принято (авто, через {delay_text}):</b>\n{block('approved')}\n\n"
        f"<b>Выходы из канала:</b>\n{block('left')}\n\n"
        f"⏳ Сейчас ждут одобрения: <b>{storage.pending_count()}</b>"
    )


def build_admin_keyboard(back: bool = False) -> InlineKeyboardMarkup:
    if back:
        return InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Назад", callback_data="refresh_stats")]])
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📅 Сегодня", callback_data="stats_today"),
            InlineKeyboardButton("📆 Неделя", callback_data="stats_week"),
        ],
        [
            InlineKeyboardButton("🗓 Месяц", callback_data="stats_month"),
            InlineKeyboardButton("♾ Всё время", callback_data="stats_all"),
        ],
        [InlineKeyboardButton("🔄 Обновить", callback_data="refresh_stats")],
    ])


def build_kick_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🟢 Kick", url=KICK_URL)]])


async def delayed_approve(bot, user_id: int, username: str | None, approve_at: float) -> None:
    delay = approve_at - time.time()
    if delay > 0:
        await asyncio.sleep(delay)

    for attempt in range(1, APPROVE_ATTEMPTS + 1):
        try:
            await bot.approve_chat_join_request(chat_id=CHANNEL_ID, user_id=user_id)
            storage.incr("approved")
            logger.info(f"APPROVED | user_id={user_id} | @{username}")
            break
        except RetryAfter as e:
            wait = e.retry_after.total_seconds() if isinstance(e.retry_after, timedelta) else e.retry_after
            logger.warning(f"Flood control on approve user_id={user_id}, waiting {wait:.0f}s")
            await asyncio.sleep(wait + 1)
        except BadRequest as e:
            logger.info(f"Could not approve user_id={user_id}: {e}")
            break
        except NetworkError as e:
            logger.warning(f"Network error on approve user_id={user_id} (attempt {attempt}): {e}")
            await asyncio.sleep(5 * attempt)
        except TelegramError as e:
            logger.warning(f"Could not approve user_id={user_id}: {e}")
            break
        except Exception:
            logger.exception(f"Unexpected error on approve user_id={user_id}")
            break
    else:
        logger.error(f"Gave up approving user_id={user_id} after {APPROVE_ATTEMPTS} attempts")

    storage.remove_pending(user_id)


def schedule_approve(bot, user_id: int, username: str | None, approve_at: float) -> None:
    storage.add_pending(user_id, username, approve_at)
    task = asyncio.create_task(delayed_approve(bot, user_id, username, approve_at))
    approve_tasks[user_id] = task

    def _cleanup(t: asyncio.Task, uid: int = user_id) -> None:
        if approve_tasks.get(uid) is t:
            del approve_tasks[uid]

    task.add_done_callback(_cleanup)


def cancel_approve(user_id: int) -> None:
    task = approve_tasks.pop(user_id, None)
    if task and not task.done():
        task.cancel()
    storage.remove_pending(user_id)


async def send_welcome(bot, user_id: int) -> None:
    if VIDEO_NOTE_FILE_ID:
        try:
            await bot.send_video_note(chat_id=user_id, video_note=VIDEO_NOTE_FILE_ID)
        except Forbidden:
            logger.info(f"User {user_id} blocked the bot / closed DMs")
            return
        except TelegramError as e:
            logger.info(f"Video note not delivered to {user_id}: {e}")

    try:
        await bot.send_message(
            chat_id=user_id,
            text="НО СНАЧАЛА ПОДПИШИСЬ НА КИК 👇",
            reply_markup=build_kick_keyboard(),
        )
    except Forbidden:
        logger.info(f"User {user_id} blocked the bot / closed DMs")
    except TelegramError as e:
        logger.warning(f"Message not delivered to {user_id}: {e}")


async def handle_join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):
    request = update.chat_join_request
    if request.chat.id != CHANNEL_ID:
        return

    user = request.from_user
    storage.incr("join")
    logger.info(f"JOIN REQUEST | user_id={user.id} | @{user.username}")

    task = approve_tasks.get(user.id)
    if task and not task.done():
        logger.info(f"Request already pending for user_id={user.id}, approve already scheduled")
        return

    schedule_approve(context.bot, user.id, user.username, time.time() + APPROVE_DELAY)
    await send_welcome(context.bot, user.id)


async def handle_member_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    member = update.chat_member
    if member.chat.id != CHANNEL_ID:
        return

    active = {ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER}
    was_member = member.old_chat_member.status in active
    is_member = member.new_chat_member.status in active
    user_id = member.new_chat_member.user.id

    if not was_member and is_member:
        if user_id in approve_tasks:
            cancel_approve(user_id)
        logger.info(f"MEMBER JOINED | user_id={user_id}")

    elif was_member and not is_member:
        storage.incr("left")
        cancel_approve(user_id)
        logger.info(f"MEMBER LEFT | user_id={user_id}")


async def handle_video_note(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    file_id = update.message.video_note.file_id
    await update.message.reply_text(
        f"✅ <b>file_id кружка получен!</b>\n\n"
        f"<code>{file_id}</code>\n\n"
        f"Добавь в <b>.env</b>:\n"
        f"<code>VIDEO_NOTE_FILE_ID={file_id}</code>\n\n"
        f"Затем перезапусти бота.",
        parse_mode=ParseMode.HTML,
    )
    logger.info(f"Video note file_id: {file_id}")


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id in ADMIN_IDS:
        await update.message.reply_text(
            "👋 <b>Панель администратора</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=build_admin_keyboard(),
        )
    else:
        await update.message.reply_text("Привет! Этот бот обрабатывает заявки в канал.")


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    await update.message.reply_text(
        build_stats_text("overview"),
        parse_mode=ParseMode.HTML,
        reply_markup=build_admin_keyboard(),
    )


async def stats_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id not in ADMIN_IDS:
        await query.answer("Нет доступа", show_alert=True)
        return

    await query.answer()
    mapping = {
        "refresh_stats": "overview",
        "stats_today": "today",
        "stats_week": "week",
        "stats_month": "month",
        "stats_all": "overview",
    }
    period = mapping.get(query.data, "overview")
    back = query.data not in ("refresh_stats", "stats_all")

    try:
        await query.edit_message_text(
            build_stats_text(period),
            parse_mode=ParseMode.HTML,
            reply_markup=build_admin_keyboard(back=back),
        )
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    if isinstance(context.error, NetworkError) and not isinstance(context.error, BadRequest):
        logger.warning(f"Network error: {context.error}")
        return
    logger.error("Unhandled error", exc_info=context.error)


async def on_startup(app: Application) -> None:
    pending = storage.all_pending()
    for user_id, username, approve_at in pending:
        schedule_approve(app.bot, user_id, username, approve_at)
    logger.info(f"Bot started | restored {len(pending)} pending approvals")


async def on_shutdown(app: Application) -> None:
    tasks = [t for t in approve_tasks.values() if not t.done()]
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    storage.conn.close()
    logger.info(f"Bot stopped | {len(tasks)} pending approvals saved")


def main() -> None:
    app = (
        Application.builder()
        .token(TOKEN)
        .concurrent_updates(True)
        .rate_limiter(AIORateLimiter(overall_max_rate=25, group_max_rate=0, max_retries=3))
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )

    app.add_handler(ChatJoinRequestHandler(handle_join_request))
    app.add_handler(ChatMemberHandler(handle_member_update, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CallbackQueryHandler(stats_callback))
    app.add_handler(MessageHandler(filters.VIDEO_NOTE & filters.ChatType.PRIVATE, handle_video_note))
    app.add_error_handler(on_error)

    app.run_polling(
        drop_pending_updates=False,
        allowed_updates=["chat_join_request", "chat_member", "message", "callback_query"],
    )


if __name__ == "__main__":
    main()
