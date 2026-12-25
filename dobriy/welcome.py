import asyncio
import logging
import time
from dataclasses import dataclass, field
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update, User
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import ContextTypes

from dobriy.config import WELCOME_BATCH_SECONDS, WELCOME_BATCH_SIZE, WELCOME_TTL
from dobriy.i18n import t
from dobriy.moderation import in_chat
from dobriy.repo import ChatRef, Repo

logger = logging.getLogger("dobriy")

RULES_PREFIX = "rules:"


def mention(user: User) -> str:
    return f'<a href="tg://user?id={user.id}">{escape(user.full_name)}</a>'


async def rules_text(repo: Repo, tenant_id: int) -> str:
    return await repo.setting(tenant_id, "rules") or t(await repo.setting(tenant_id, "lang"), "rules_default")


@dataclass
class Batch:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    message_id: int | None = None
    created_at: float = 0.0
    mentions: list[str] = field(default_factory=list)


class GroupWelcome:
    def __init__(self, repo: Repo):
        self.repo = repo
        self._batches: dict[int, Batch] = {}
        self._tasks: set[asyncio.Task] = set()

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        chat = await self.repo.chat(member.chat.id)
        if not chat or chat.kind != "group":
            return
        if not in_chat(member.old_chat_member) and in_chat(member.new_chat_member):
            await self.greet(context.bot, chat, member.new_chat_member.user)

    async def show_rules(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        chat = await self.repo.chat(int(query.data.removeprefix(RULES_PREFIX)))
        if chat is None:
            await query.answer()
            return
        await query.answer(await rules_text(self.repo, chat.tenant_id), show_alert=True)

    async def greet(self, bot: Bot, chat: ChatRef, user: User) -> None:
        tenant_id = chat.tenant_id
        if user.is_bot or not (
            await self.repo.enabled(tenant_id, "bot_enabled") and await self.repo.enabled(tenant_id, "group_welcome")
        ):
            return

        lang = await self.repo.setting(tenant_id, "lang")
        batch = self._batches.setdefault(chat.chat_id, Batch())
        async with batch.lock:
            if self._can_extend(batch) and await self._extend(bot, chat.chat_id, batch, lang, user):
                return
            batch.mentions = [mention(user)]
            try:
                message = await bot.send_message(
                    chat_id=chat.chat_id,
                    text=t(lang, "group_welcome", names=", ".join(batch.mentions)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=self._keyboard(lang, chat.chat_id),
                    disable_notification=True,
                )
            except TelegramError as e:
                batch.message_id = None
                logger.warning(f"Could not send group welcome in {chat.chat_id}: {e}")
                return
            batch.message_id = message.message_id
            batch.created_at = time.monotonic()
            await self.schedule_delete(bot, chat.chat_id, message.message_id, time.time() + WELCOME_TTL)

    @staticmethod
    def _keyboard(lang: str, chat_id: int) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton(t(lang, "rules_button"), callback_data=f"{RULES_PREFIX}{chat_id}")]]
        )

    @staticmethod
    def _can_extend(batch: Batch) -> bool:
        return (
            batch.message_id is not None
            and time.monotonic() - batch.created_at < WELCOME_BATCH_SECONDS
            and len(batch.mentions) < WELCOME_BATCH_SIZE
        )

    async def _extend(self, bot: Bot, chat_id: int, batch: Batch, lang: str, user: User) -> bool:
        batch.mentions.append(mention(user))
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=batch.message_id,
                text=t(lang, "group_welcome", names=", ".join(batch.mentions)),
                parse_mode=ParseMode.HTML,
                reply_markup=self._keyboard(lang, chat_id),
            )
        except TelegramError as e:
            logger.warning(f"Could not extend group welcome {batch.message_id} in {chat_id}: {e}")
            return False
        return True

    async def schedule_delete(
        self, bot: Bot, chat_id: int, message_id: int, delete_at: float, save: bool = True
    ) -> None:
        if save:
            await self.repo.add_cleanup(chat_id, message_id, delete_at)
        task = asyncio.create_task(self._delete_later(bot, chat_id, message_id, delete_at))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def restore(self, bot: Bot) -> int:
        rows = await self.repo.all_cleanups()
        for chat_id, message_id, delete_at in rows:
            await self.schedule_delete(bot, chat_id, message_id, delete_at, save=False)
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
        except TelegramError as e:
            logger.info(f"Could not delete group welcome {message_id}: {e}")
        await self.repo.remove_cleanup(chat_id, message_id)
        batch = self._batches.get(chat_id)
        if batch and batch.message_id == message_id:
            batch.message_id = None
