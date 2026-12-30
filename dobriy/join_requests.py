import asyncio
import logging
import time
from datetime import timedelta

from telegram import Bot, ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import ContextTypes

from dobriy.config import APPROVE_ATTEMPTS, APPROVE_RETRY_SECONDS
from dobriy.i18n import t
from dobriy.repo import Repo

logger = logging.getLogger("dobriy")

ACTIVE_STATUSES = {ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER}
Key = tuple[int, int]


async def welcome_markup(repo: Repo, tenant_id: int) -> InlineKeyboardMarkup | None:
    buttons = await repo.json_setting(tenant_id, "buttons")
    if not buttons:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(b["text"], url=b["url"])] for b in buttons])


async def welcome_text(repo: Repo, tenant_id: int) -> str:
    return await repo.setting(tenant_id, "welcome_text") or t(await repo.setting(tenant_id, "lang"), "welcome_default")


class JoinRequests:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.tasks: dict[Key, asyncio.Task] = {}
        self.stops: dict[Key, asyncio.Event] = {}

    async def handle_join_request(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        request = update.chat_join_request
        chat = await self.repo.chat(request.chat.id)
        if not chat or chat.kind != "channel":
            return

        tenant_id, user = chat.tenant_id, request.from_user
        await self.repo.incr(tenant_id, "join")
        await self.repo.record_join(tenant_id)
        logger.info(f"JOIN REQUEST | tenant={tenant_id} | user_id={user.id} | @{user.username}")
        if not await self.repo.running(tenant_id):
            return

        key = (chat.chat_id, user.id)
        task = self.tasks.get(key)
        if task and not task.done():
            return

        if await self.repo.enabled(tenant_id, "auto_approve"):
            delay = int(await self.repo.setting(tenant_id, "approve_delay"))
            await self.schedule(context.bot, key, tenant_id, user.username, time.time() + delay)
        if await self.repo.enabled(tenant_id, "welcome"):
            await self._send_welcome(context.bot, tenant_id, user.id)

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        chat = await self.repo.chat(member.chat.id)
        if not chat or chat.kind != "channel":
            return

        was_member = member.old_chat_member.status in ACTIVE_STATUSES
        is_member = member.new_chat_member.status in ACTIVE_STATUSES
        key = (chat.chat_id, member.new_chat_member.user.id)
        if not was_member and is_member:
            await self.repo.member_joined(chat.tenant_id, "channel", key[1])
            if key in self.tasks:
                await self.cancel(key)
        elif was_member and not is_member:
            await self.repo.incr(chat.tenant_id, "left")
            await self.repo.member_left(chat.tenant_id, "channel", key[1])
            await self.cancel(key)

    async def schedule(
        self, bot: Bot, key: Key, tenant_id: int, username: str | None, approve_at: float, save: bool = True
    ) -> None:
        if save:
            await self.repo.add_pending(key[0], key[1], tenant_id, username, approve_at)
        stop = asyncio.Event()
        task = asyncio.create_task(self._approve_later(bot, key, tenant_id, username, approve_at, stop))
        self.tasks[key] = task
        self.stops[key] = stop

        def cleanup(finished: asyncio.Task, k: Key = key) -> None:
            if self.tasks.get(k) is finished:
                del self.tasks[k]
                self.stops.pop(k, None)

        task.add_done_callback(cleanup)

    async def cancel(self, key: Key) -> None:
        stop = self.stops.pop(key, None)
        if stop:
            stop.set()
        self.tasks.pop(key, None)
        await self.repo.remove_pending(*key)

    async def restore(self, bot: Bot) -> int:
        rows = await self.repo.all_pending()
        for channel_id, user_id, tenant_id, username, approve_at in rows:
            await self.schedule(bot, (channel_id, user_id), tenant_id, username, approve_at, save=False)
        return len(rows)

    async def stop(self) -> int:
        running = [task for task in self.tasks.values() if not task.done()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        return len(running)

    async def _approve_later(
        self, bot: Bot, key: Key, tenant_id: int, username: str | None, approve_at: float, stop: asyncio.Event
    ) -> None:
        channel_id, user_id = key
        if await self._stopped_within(stop, approve_at - time.time()):
            return
        if not (await self.repo.running(tenant_id) and await self.repo.enabled(tenant_id, "auto_approve")):
            await self.repo.remove_pending(*key)
            return

        for attempt in range(1, APPROVE_ATTEMPTS + 1):
            try:
                await bot.approve_chat_join_request(chat_id=channel_id, user_id=user_id)
                await self.repo.incr(tenant_id, "approved")
                logger.info(f"APPROVED | tenant={tenant_id} | user_id={user_id} | @{username}")
                break
            except RetryAfter as e:
                wait = e.retry_after.total_seconds() if isinstance(e.retry_after, timedelta) else e.retry_after
                await asyncio.sleep(wait + 1)
            except BadRequest as e:
                await self.repo.incr(tenant_id, "approve_failed")
                logger.info(f"Could not approve user_id={user_id} in {channel_id}: {e}")
                break
            except NetworkError as e:
                logger.warning(f"Network error on approve user_id={user_id} (attempt {attempt}): {e}")
                if await self._stopped_within(stop, APPROVE_RETRY_SECONDS * attempt):
                    return
            except TelegramError as e:
                await self.repo.incr(tenant_id, "approve_failed")
                logger.warning(f"Could not approve user_id={user_id} in {channel_id}: {e}")
                break
        else:
            logger.error(f"Could not approve user_id={user_id} in {channel_id}, will retry after restart")
            return

        await self.repo.remove_pending(*key)

    @staticmethod
    async def _stopped_within(stop: asyncio.Event, seconds: float) -> bool:
        if seconds <= 0:
            return stop.is_set()
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
            return True
        except TimeoutError:
            return False

    async def _send_welcome(self, bot: Bot, tenant_id: int, user_id: int) -> None:
        video_note = await self.repo.setting(tenant_id, "video_note")
        if video_note:
            try:
                await bot.send_video_note(chat_id=user_id, video_note=video_note)
            except Forbidden:
                await self.repo.incr(tenant_id, "welcome_failed")
                return
            except TelegramError as e:
                logger.info(f"Video note not delivered to {user_id}: {e}")

        try:
            await bot.send_message(
                chat_id=user_id,
                text=await welcome_text(self.repo, tenant_id),
                reply_markup=await welcome_markup(self.repo, tenant_id),
            )
            await self.repo.incr(tenant_id, "welcome_sent")
        except TelegramError as e:
            await self.repo.incr(tenant_id, "welcome_failed")
            logger.info(f"Welcome not delivered to {user_id}: {e}")
