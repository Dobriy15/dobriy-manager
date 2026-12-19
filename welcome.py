import asyncio
import logging
import time
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update, User
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import ContextTypes

from config import WELCOME_BATCH_SECONDS, WELCOME_BATCH_SIZE, WELCOME_TTL
from moderation import Moderator, in_chat
from storage import Storage

logger = logging.getLogger("joinbot")

RULES_CALLBACK = "rules"
RULES_KEYBOARD = InlineKeyboardMarkup([[InlineKeyboardButton("Правила чата", callback_data=RULES_CALLBACK)]])


def mention(user: User) -> str:
    return f'<a href="tg://user?id={user.id}">{escape(user.full_name)}</a>'


class GroupWelcome:
    def __init__(self, storage: Storage, moderator: Moderator):
        self.storage = storage
        self.moderator = moderator
        self._lock = asyncio.Lock()
        self._message_id: int | None = None
        self._created_at = 0.0
        self._mentions: list[str] = []
        self._tasks: set[asyncio.Task] = set()

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        group_id = self.moderator.group_id
        if group_id is None or member.chat.id != group_id:
            return
        if not in_chat(member.old_chat_member) and in_chat(member.new_chat_member):
            await self.greet(context.bot, group_id, member.new_chat_member.user)

    async def show_rules(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.callback_query.answer(self.storage.setting("rules"), show_alert=True)

    async def greet(self, bot: Bot, chat_id: int, user: User) -> None:
        if user.is_bot or not (self.storage.enabled("bot_enabled") and self.storage.enabled("group_welcome")):
            return

        async with self._lock:
            if self._can_extend() and await self._extend(bot, chat_id, user):
                return

            self._mentions = [mention(user)]
            try:
                message = await bot.send_message(
                    chat_id=chat_id,
                    text=self._text(),
                    parse_mode=ParseMode.HTML,
                    reply_markup=RULES_KEYBOARD,
                    disable_notification=True,
                )
            except TelegramError as e:
                self._message_id = None
                logger.warning(f"Could not send group welcome for user_id={user.id}: {e}")
                return

            self._message_id = message.message_id
            self._created_at = time.monotonic()
            self.schedule_delete(bot, chat_id, message.message_id, time.time() + WELCOME_TTL)
            logger.info(f"GROUP WELCOME | user_id={user.id} | msg={message.message_id}")

    def _can_extend(self) -> bool:
        return (
            self._message_id is not None
            and time.monotonic() - self._created_at < WELCOME_BATCH_SECONDS
            and len(self._mentions) < WELCOME_BATCH_SIZE
        )

    async def _extend(self, bot: Bot, chat_id: int, user: User) -> bool:
        self._mentions.append(mention(user))
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=self._message_id,
                text=self._text(),
                parse_mode=ParseMode.HTML,
                reply_markup=RULES_KEYBOARD,
            )
        except TelegramError as e:
            logger.warning(f"Could not extend group welcome {self._message_id}: {e}")
            return False
        logger.info(f"GROUP WELCOME | user_id={user.id} | msg={self._message_id} (added)")
        return True

    def _text(self) -> str:
        names = ", ".join(self._mentions)
        return f"{names}, добро пожаловать в чат! Прочитай правила, это займёт пару секунд."

    def schedule_delete(self, bot: Bot, chat_id: int, message_id: int, delete_at: float) -> None:
        self.storage.add_cleanup(chat_id, message_id, delete_at)
        task = asyncio.create_task(self._delete_later(bot, chat_id, message_id, delete_at))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def restore(self, bot: Bot) -> int:
        rows = self.storage.all_cleanups()
        for chat_id, message_id, delete_at in rows:
            task = asyncio.create_task(self._delete_later(bot, chat_id, message_id, delete_at))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return len(rows)

    async def stop(self) -> None:
        running = list(self._tasks)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    async def _delete_later(self, bot: Bot, chat_id: int, message_id: int, delete_at: float) -> None:
        delay = delete_at - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except NetworkError as e:
            if not isinstance(e, BadRequest):
                logger.warning(f"Could not delete group welcome {message_id}, will retry after restart: {e}")
                return
            logger.info(f"Group welcome {message_id} already gone: {e}")
        except TelegramError as e:
            logger.info(f"Could not delete group welcome {message_id}: {e}")
        self.storage.remove_cleanup(chat_id, message_id)
        if self._message_id == message_id:
            self._message_id = None
