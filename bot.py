import asyncio
import logging
import os
from logging.handlers import RotatingFileHandler

from telegram import Bot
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
    filters,
)

from admin import AdminPanel
from config import DB_PATH, DEFAULT_SETTINGS, DEFAULT_STOPWORDS, LOG_PATH, TOKEN, WATCHDOG_FAILURES, WATCHDOG_INTERVAL
from join_requests import JoinRequests
from moderation import Moderator
from storage import Storage
from welcome import RULES_CALLBACK, GroupWelcome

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
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return logging.getLogger("joinbot")


logger = setup_logging()


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, NetworkError) and not isinstance(context.error, BadRequest):
        logger.warning(f"Network error: {context.error}")
        return
    logger.error("Unhandled error", exc_info=context.error)


async def watchdog(bot: Bot) -> None:
    failures = 0
    while True:
        await asyncio.sleep(WATCHDOG_INTERVAL)
        try:
            await bot.get_me()
            if failures:
                logger.info("Watchdog: Telegram API reachable again")
            failures = 0
        except TelegramError as e:
            failures += 1
            logger.warning(f"Watchdog: Telegram API check failed ({failures}/{WATCHDOG_FAILURES}): {e}")
            if failures >= WATCHDOG_FAILURES:
                logger.error("Watchdog: bot cannot reach Telegram API, restarting the process")
                logging.shutdown()
                os._exit(1)


def build_application() -> Application:
    storage = Storage(DB_PATH, DEFAULT_STOPWORDS, DEFAULT_SETTINGS)
    join_requests = JoinRequests(storage)
    moderator = Moderator(storage)
    admin = AdminPanel(storage, moderator)
    welcome = GroupWelcome(storage, moderator)
    background: list[asyncio.Task] = []

    async def on_startup(app: Application) -> None:
        background.append(asyncio.create_task(watchdog(app.bot)))
        welcome.restore(app.bot)
        restored = join_requests.restore(app.bot)
        await moderator.setup(app.bot)
        logger.info(f"Bot started | restored {restored} pending approvals | group {moderator.group_label}")

    async def on_shutdown(app: Application) -> None:
        for task in background:
            task.cancel()
        await welcome.stop()
        saved = await join_requests.stop()
        storage.close()
        logger.info(f"Bot stopped | {saved} pending approvals saved")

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
    app.add_handler(ChatJoinRequestHandler(join_requests.handle_join_request))
    app.add_handler(ChatMemberHandler(join_requests.handle_member_update, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(moderator.handle_bot_status, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("start", admin.start, filters=private))
    app.add_handler(CommandHandler("stats", admin.start, filters=private))
    app.add_handler(CommandHandler("words", admin.words, filters=private))
    app.add_handler(CommandHandler("addword", admin.add_word, filters=private))
    app.add_handler(CommandHandler("delword", admin.delete_word, filters=private))
    app.add_handler(CommandHandler("rules", admin.rules, filters=private))
    app.add_handler(CommandHandler("setrules", admin.set_rules, filters=private))
    app.add_handler(CallbackQueryHandler(welcome.show_rules, pattern=f"^{RULES_CALLBACK}$"))
    app.add_handler(CallbackQueryHandler(admin.callback))
    app.add_handler(MessageHandler(filters.VIDEO_NOTE & private, admin.video_note))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.UpdateType.MESSAGES, moderator.handle_message))
    app.add_handler(ChatMemberHandler(moderator.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=1)
    app.add_handler(ChatMemberHandler(welcome.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=2)
    app.add_error_handler(on_error)
    return app


def main() -> None:
    build_application().run_polling(drop_pending_updates=False, allowed_updates=ALLOWED_UPDATES)


if __name__ == "__main__":
    main()
