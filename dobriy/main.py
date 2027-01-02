import asyncio
import logging
import os
import time
from logging.handlers import RotatingFileHandler

from telegram import Bot, Update
from telegram.error import BadRequest, Conflict, NetworkError, TelegramError
from telegram.ext import (
    AIORateLimiter,
    Application,
    CallbackQueryHandler,
    ChatJoinRequestHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PreCheckoutQueryHandler,
    TypeHandler,
    filters,
)

from dobriy import db, metrics
from dobriy.antiraid import AntiRaid
from dobriy.audience import Audience
from dobriy.billing import Billing
from dobriy.captcha import CAPTCHA_PREFIX, Captcha
from dobriy.config import DATABASE_URL, LOG_PATH, METRICS_PORT, TOKEN, WATCHDOG_FAILURES, WATCHDOG_INTERVAL
from dobriy.digest import Digest
from dobriy.giveaways import ENTER_PREFIX, Giveaways
from dobriy.join_requests import JoinRequests
from dobriy.links import Links
from dobriy.moderation import Moderator
from dobriy.owner import OwnerPanel
from dobriy.paid import REQUEST_PAID, Paid
from dobriy.panel import Panel
from dobriy.platforms import Clients, Kick, Twitch, YouTube
from dobriy.posts import Posts
from dobriy.profile import publish_profile
from dobriy.repo import Repo
from dobriy.rss import Feeds
from dobriy.streams import StreamsPanel, StreamWatcher
from dobriy.suggest import DECIDE_PREFIX, Suggestions
from dobriy.team import Team
from dobriy.tenants import ACTIVE, Tenants
from dobriy.vip import Vip
from dobriy.welcome import RULES_PREFIX, GroupWelcome

ALLOWED_UPDATES = [
    "chat_join_request",
    "chat_member",
    "my_chat_member",
    "message",
    "edited_message",
    "callback_query",
    "pre_checkout_query",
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


CONFLICT_LOG_SECONDS = 300
last_conflict_log = float("-inf")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    global last_conflict_log
    if isinstance(context.error, Conflict):
        metrics.TELEGRAM_ERRORS.labels("conflict").inc()
        now = time.monotonic()
        if now - last_conflict_log >= CONFLICT_LOG_SECONDS:
            last_conflict_log = now
            logger.warning(
                "Another copy of the bot is running with the same BOT_TOKEN. "
                "Stop the other copy: only one can receive updates at a time"
            )
        return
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
    billing = Billing(repo, tenants)
    captcha = Captcha(repo)
    digest = Digest(repo, tenants)
    posts = Posts(repo, tenants, cleaner=welcome.schedule_delete)
    antiraid = AntiRaid(repo, tenants)
    clients = Clients(Twitch(), Kick(), YouTube())
    watcher = StreamWatcher(repo, tenants, clients)
    streams = StreamsPanel(repo, tenants, clients)
    vip = Vip(repo, tenants, clients)
    giveaways = Giveaways(repo, tenants)
    links = Links(repo, tenants)
    paid = Paid(repo, tenants)
    audience = Audience(repo, tenants)
    suggestions = Suggestions(repo, tenants)
    feeds = Feeds(repo, tenants)
    team = Team(repo, tenants)
    panel = Panel(
        repo,
        tenants,
        moderator,
        billing,
        posts,
        antiraid,
        sections=(streams, vip, giveaways, links, paid, audience, suggestions, feeds, team),
        vip=vip,
        team=team,
        audience=audience,
        suggestions=suggestions,
        joins=join_requests,
    )
    owner = OwnerPanel(repo, tenants, billing)
    background: list[asyncio.Task] = []

    async def on_startup(app: Application) -> None:
        metrics.serve(METRICS_PORT)
        metrics.PENDING_APPROVALS.set_function(lambda: len(join_requests.tasks))
        await tenants.restore_rights(app.bot, await repo.all_chats())
        restored = await join_requests.restore(app.bot)
        await welcome.restore(app.bot)
        await captcha.restore(app.bot)
        background.append(asyncio.create_task(watchdog(app.bot)))
        background.append(asyncio.create_task(publish_profile(app.bot)))
        background.append(asyncio.create_task(billing.reminders_loop(app.bot)))
        background.append(asyncio.create_task(digest.loop(app.bot)))
        background.append(asyncio.create_task(posts.loop(app.bot)))
        background.append(asyncio.create_task(antiraid.loop(app.bot)))
        background.append(asyncio.create_task(watcher.loop(app.bot)))
        background.append(asyncio.create_task(vip.loop(app.bot)))
        background.append(asyncio.create_task(giveaways.loop(app.bot)))
        background.append(asyncio.create_task(audience.loop(app.bot)))
        background.append(asyncio.create_task(feeds.loop(app.bot)))
        logger.info(f"Dobriy Manager started | restored {restored} pending approvals")

    async def on_shutdown(app: Application) -> None:
        for task in background:
            task.cancel()
        await welcome.stop()
        await captcha.stop()
        await vip.stop()
        await clients.close()
        await feeds.close()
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

    async def bot_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        change = update.my_chat_member
        user = change.from_user
        added = change.new_chat_member.status in ACTIVE
        if user and added and not await repo.chat(change.chat.id):
            for picker, key in ((vip, "vip_pending"), (paid, "paid_pending")):
                pending = picker.pending_tenant(context.user_data)
                if pending and await tenants.level(user.id, pending) >= picker.LEVEL:
                    context.user_data.pop(key, None)
                    await picker.attach(context.bot, user.id, pending, change.chat.id, change.chat.title or "")
                    return
        await tenants.handle_bot_status(update, context)

    app.add_handler(ChatMemberHandler(bot_status, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatJoinRequestHandler(join_requests.handle_join_request))
    app.add_handler(ChatMemberHandler(join_requests.handle_member_update, ChatMemberHandler.CHAT_MEMBER))

    async def private_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        if message.text and await owner.handle_text(update, context):
            return
        for section in (suggestions, posts, streams, giveaways, links, paid, audience, feeds):
            if await section.handle_message(update, context):
                return
        if message.video_note:
            await panel.handle_video_note(update, context)
        elif message.text:
            await panel.handle_text(update, context)

    async def chat_shared(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message.chat_shared.request_id == REQUEST_PAID:
            await paid.handle_chat_shared(update, context)
        else:
            await vip.handle_chat_shared(update, context)

    async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        context.user_data.pop("owner_await", None)
        context.user_data.pop("broadcast", None)
        await panel.cancel(update, context)

    app.add_handler(PreCheckoutQueryHandler(billing.pre_checkout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, billing.successful_payment))
    app.add_handler(CommandHandler(["start", "stats"], panel.start, filters=private))
    app.add_handler(CommandHandler("cancel", cancel, filters=private))
    app.add_handler(CommandHandler("stop", audience.stop, filters=private))
    app.add_handler(CommandHandler("paysupport", billing.paysupport, filters=private))
    app.add_handler(CommandHandler("terms", billing.terms, filters=private))
    app.add_handler(CommandHandler("admin", owner.command, filters=private))
    app.add_handler(CallbackQueryHandler(welcome.show_rules, pattern=f"^{RULES_PREFIX}"))
    app.add_handler(CallbackQueryHandler(owner.callback, pattern="^o:"))
    app.add_handler(CallbackQueryHandler(captcha.callback, pattern=f"^{CAPTCHA_PREFIX}"))
    app.add_handler(CallbackQueryHandler(giveaways.enter, pattern=f"^{ENTER_PREFIX}"))
    app.add_handler(CallbackQueryHandler(suggestions.decide, pattern=f"^{DECIDE_PREFIX}"))
    app.add_handler(CallbackQueryHandler(panel.callback))
    app.add_handler(MessageHandler(private & filters.StatusUpdate.CHAT_SHARED, chat_shared))
    content = (
        (filters.TEXT & ~filters.COMMAND)
        | filters.VIDEO_NOTE
        | filters.PHOTO
        | filters.VIDEO
        | filters.ANIMATION
        | filters.Document.ALL
        | filters.AUDIO
        | filters.VOICE
        | filters.POLL
    )
    app.add_handler(MessageHandler(private & content, private_message))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.UpdateType.MESSAGES, moderator.handle_message))
    app.add_handler(ChatMemberHandler(moderator.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=1)
    app.add_handler(ChatMemberHandler(welcome.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=2)
    app.add_handler(ChatMemberHandler(antiraid.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=3)
    app.add_handler(ChatMemberHandler(captcha.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=4)
    app.add_handler(ChatMemberHandler(vip.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=5)
    app.add_handler(ChatMemberHandler(paid.handle_member_update, ChatMemberHandler.CHAT_MEMBER), group=6)
    app.add_error_handler(on_error)
    return app


def main() -> None:
    build_application().run_polling(drop_pending_updates=False, allowed_updates=ALLOWED_UPDATES)
