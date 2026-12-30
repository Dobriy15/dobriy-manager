import asyncio
import contextlib
import logging
import time

from telegram import Bot, ChatMember, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, Update, User
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.antiraid import raid_active, saved_permissions
from dobriy.config import CAPTCHA_SECONDS
from dobriy.i18n import t
from dobriy.moderation import in_chat
from dobriy.repo import ChatRef, Repo
from dobriy.welcome import mention

logger = logging.getLogger("dobriy")

CAPTCHA_PREFIX = "cap:"
KICK_BAN_SECONDS = 60

Key = tuple[int, int]


class Captcha:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.tasks: dict[Key, asyncio.Task] = {}

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        chat = await self.repo.chat(member.chat.id)
        if not chat or chat.kind != "group":
            return
        user = member.new_chat_member.user
        was_in, is_in = in_chat(member.old_chat_member), in_chat(member.new_chat_member)
        if was_in and not is_in:
            await self._release(context.bot, (chat.chat_id, user.id))
            return
        if was_in or not is_in or user.is_bot:
            return
        if member.new_chat_member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER):
            return
        if member.from_user and member.from_user.id != user.id:
            return
        if not await self.repo.running(chat.tenant_id):
            return
        if await self.repo.enabled(chat.tenant_id, "captcha") or await raid_active(self.repo, chat.tenant_id):
            await self.challenge(context.bot, chat, user)

    async def challenge(self, bot: Bot, chat: ChatRef, user: User) -> None:
        key = (chat.chat_id, user.id)
        try:
            await bot.restrict_chat_member(chat.chat_id, user.id, ChatPermissions.no_permissions())
        except TelegramError as e:
            logger.warning(f"Captcha restriction failed in {chat.chat_id} for {user.id}: {e}")
            return
        lang = await self.repo.setting(chat.tenant_id, "lang")
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        t(lang, "captcha_button"), callback_data=f"{CAPTCHA_PREFIX}{chat.chat_id}:{user.id}"
                    )
                ]
            ]
        )
        message_id = None
        try:
            sent = await bot.send_message(
                chat.chat_id,
                t(lang, "captcha_text", name=mention(user), minutes=max(1, CAPTCHA_SECONDS // 60)),
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
                disable_notification=True,
            )
            message_id = sent.message_id
        except TelegramError as e:
            logger.warning(f"Captcha message not sent in {chat.chat_id}: {e}")
        deadline = time.time() + CAPTCHA_SECONDS
        await self.repo.add_captcha(chat.chat_id, user.id, chat.tenant_id, message_id, deadline)
        self._schedule(bot, key, deadline)
        logger.info(f"CAPTCHA | chat={chat.chat_id} | user_id={user.id}")

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        chat_id, _, user_id = query.data.removeprefix(CAPTCHA_PREFIX).partition(":")
        chat = await self.repo.chat(int(chat_id)) if chat_id.lstrip("-").isdigit() else None
        if chat is None or not user_id.isdigit():
            await query.answer()
            return
        lang = await self.repo.setting(chat.tenant_id, "lang")
        if query.from_user.id != int(user_id):
            await query.answer(t(lang, "captcha_not_you"), show_alert=True)
            return
        row = await self.repo.pop_captcha(chat.chat_id, int(user_id))
        if row is None:
            await query.answer()
            return
        self._cancel((chat.chat_id, int(user_id)))
        try:
            permissions = None
            if await raid_active(self.repo, chat.tenant_id):
                permissions = await saved_permissions(self.repo, chat.tenant_id)
            if permissions is None:
                permissions = (await context.bot.get_chat(chat.chat_id)).permissions
            permissions = permissions or ChatPermissions.all_permissions()
            await context.bot.restrict_chat_member(chat.chat_id, int(user_id), permissions)
        except TelegramError as e:
            logger.warning(f"Captcha release failed in {chat.chat_id} for {user_id}: {e}")
        await self._delete(context.bot, chat.chat_id, row.message_id)
        await self.repo.incr(chat.tenant_id, "captcha_pass")
        await query.answer(t(lang, "captcha_ok"))

    async def expire(self, bot: Bot, key: Key) -> None:
        row = await self.repo.pop_captcha(*key)
        if row is None:
            return
        chat_id, user_id = key
        try:
            await bot.ban_chat_member(chat_id, user_id, until_date=int(time.time()) + KICK_BAN_SECONDS)
            await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
        except TelegramError as e:
            logger.warning(f"Captcha kick failed in {chat_id} for {user_id}: {e}")
        await self._delete(bot, chat_id, row.message_id)
        await self.repo.incr(row.tenant_id, "captcha_kick")
        logger.info(f"CAPTCHA KICK | chat={chat_id} | user_id={user_id}")

    async def _release(self, bot: Bot, key: Key) -> None:
        row = await self.repo.pop_captcha(*key)
        if row is None:
            return
        self._cancel(key)
        await self._delete(bot, key[0], row.message_id)

    @staticmethod
    async def _delete(bot: Bot, chat_id: int, message_id: int | None) -> None:
        if not message_id:
            return
        with contextlib.suppress(TelegramError):
            await bot.delete_message(chat_id, message_id)

    def _schedule(self, bot: Bot, key: Key, deadline: float) -> None:
        self._cancel(key)

        async def wait() -> None:
            await asyncio.sleep(max(0.0, deadline - time.time()))
            await self.expire(bot, key)

        task = asyncio.create_task(wait())
        self.tasks[key] = task
        task.add_done_callback(lambda done: self.tasks.pop(key, None) if self.tasks.get(key) is done else None)

    def _cancel(self, key: Key) -> None:
        task = self.tasks.pop(key, None)
        if task and task is not asyncio.current_task():
            task.cancel()

    async def restore(self, bot: Bot) -> int:
        rows = await self.repo.all_captchas()
        for row in rows:
            self._schedule(bot, (row.chat_id, row.user_id), row.deadline)
        return len(rows)

    async def stop(self) -> None:
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
