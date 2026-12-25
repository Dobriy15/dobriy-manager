import asyncio
import logging
import os
from logging.handlers import RotatingFileHandler

from telegram import Bot, Update
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import (
    AIORateLimiter,
    Application,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from dobriy import db, metrics
from dobriy.config import DATABASE_URL, LOG_PATH, METRICS_PORT, TOKEN, WATCHDOG_FAILURES, WATCHDOG_INTERVAL
from dobriy.join_requests import JoinRequests
from dobriy.moderation import Moderator
from dobriy.panel import Panel
from dobriy.profile import publish_profile
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.welcome import RULES_PREFIX, GroupWelcome

ALLOWED_UPDATES = [
    "chat_join_request",
    "chat_member",
    "my_chat_member",
    "message",
    "edited_message",
    "callback_query",
]


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).replace(TOKEN, "<BOT_TOKEN>")


def setup_logging() -> logging.Logger:
    formatter = RedactingFormatter("%(asctime)s | %(levelname)s | %(message)s")
    file_handler = RotatingFileHandler(LOG_PATH, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    stream_handler = logging.StreamHandler()
    for handler in (file_handler, stream_handler):
        handler.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers = [file_handler, stream_handler]
    for name in ("httpx", "httpcore", "sqlalchemy.engine"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return logging.getLogger("dobriy")


logger = setup_logging()


async def watchdog(bot: Bot) -> None:
    failures = 0
    while True:
        await asyncio.sleep(WATCHDOG_INTERVAL)
        try:
            await bot.get_me()
            failures = 0
        except TelegramError as e:
            failures += 1
            metrics.WATCHDOG_FAILURES.inc()
            logger.warning(f"Watchdog: Telegram API check failed ({failures}/{WATCHDOG_FAILURES}): {e}")
            if failures >= WATCHDOG_FAILURES:
                logger.error("Watchdog: bot cannot reach Telegram API, restarting the process")
                logging.shutdown()
                os._exit(1)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, NetworkError) and not isinstance(context.error, BadRequest):
        metrics.TELEGRAM_ERRORS.labels("network").inc()
        logger.warning(f"Network error: {context.error}")
        return
    metrics.TELEGRAM_ERRORS.labels("telegram" if isinstance(context.error, TelegramError) else "internal").inc()
    logger.error("Unhandled error", exc_info=context.error)


def build_application(database_url: str = DATABASE_URL) -> Application:
    repo = Repo(db.make_engine(database_url))
    tenants = Tenants(repo)
    join_requests = JoinRequests(repo)
    moderator = Moderator(repo)
    welcome = GroupWelcome(repo)
    panel = Panel(repo, tenants, moderator)
    background: list[asyncio.Task] = []

    async def on_startup(app: Application) -> None:
        metrics.serve(METRICS_PORT)
        metrics.PENDING_APPROVALS.set_function(lambda: len(join_requests.tasks))
        await tenants.restore_rights(app.bot, await repo.all_chats())
        restored = await join_requests.restore(app.bot)
        await welcome.restore(app.bot)
        background.append(asyncio.create_task(watchdog(app.bot)))
        background.append(asyncio.create_task(publish_profile(app.bot)))
        logger.info(f"Dobriy Manager started | restored {restored} pending approvals")

    async def on_shutdown(app: Application) -> None:
        for task in background:
            task.cancel()
        await welcome.stop()
        saved = await join_requests.stop()
        await repo.close()
        logger.info(f"Dobriy Manager stopped | {saved} pending approvals saved")

    app = (
        Application.builder()
        .token(TOKEN)
        .concurrent_updates(True)
        .rate_limiter(AIORateLimiter(overall_max_rate=25, group_max_rate=0, max_retries=3))
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )

    private = filters.ChatType.PRIVATE
    app.add_handler(TypeHandler(Update, metrics.count_update), group=-1)
    app.add_handler(ChatMemberHandler(tenants.handle_bot_status, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatJoinRequestHandler(join_requests.handle_join_request))
    app.add_handler(ChatMemberHandler(join_requests.handle_member_update, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(CommandHandler(["start", "stats"], panel.start, filters=private))
    app.add_handler(CommandHandler("cancel", panel.cancel, filters=private))
    app.add_handler(CallbackQueryHandler(welcome.show_rules, pattern=f"^{RULES_PREFIX}"))
    app.add_handler(CallbackQueryHandler(panel.callback))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, panel.handle_text))
    app.add_handler(MessageHandler(private & filters.VIDEO_NOTE, panel.handle_video_note))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.UpdateType.MESSAGES, moderator.handle_message))
    app.add_handler(ChatMemberHandler(moderator.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=1)
    app.add_handler(ChatMemberHandler(welcome.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=2)
    app.add_error_handler(on_error)
    return app


def main() -> None:
    build_application().run_polling(drop_pending_updates=False, allowed_updates=ALLOWED_UPDATES)
