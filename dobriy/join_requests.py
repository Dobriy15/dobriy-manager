import asyncio
import contextlib
import logging
import time
from datetime import timedelta

from telegram import Bot, ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import ContextTypes

from dobriy.config import APPROVE_ATTEMPTS, APPROVE_RETRY_SECONDS
from dobriy.i18n import t
from dobriy.links import link_id_of
from dobriy.repo import Repo

logger = logging.getLogger("dobriy")

ACTIVE_STATUSES = {ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER}
Key = tuple[int, int]
BULK_BATCH = 200
BULK_ATTEMPTS = 3
BULK_PER_MINUTE = 1200


def subscribe_url(bot: Bot, tenant_id: int, link_id: int | None = None) -> str:
    return f"https://t.me/{bot.username}?start=s{tenant_id}" + (f"_{link_id}" if link_id else "")


async def welcome_markup(
    repo: Repo, tenant_id: int, bot: Bot | None = None, link_id: int | None = None
) -> InlineKeyboardMarkup | None:
    rows = [[InlineKeyboardButton(b["text"], url=b["url"])] for b in await repo.json_setting(tenant_id, "buttons")]
    if bot is not None and await repo.enabled(tenant_id, "lead_button"):
        lang = await repo.setting(tenant_id, "lang")
        rows.append([InlineKeyboardButton(t(lang, "btn_lead"), url=subscribe_url(bot, tenant_id, link_id))])
    return InlineKeyboardMarkup(rows) if rows else None


async def welcome_text(repo: Repo, tenant_id: int) -> str:
    return await repo.setting(tenant_id, "welcome_text") or t(await repo.setting(tenant_id, "lang"), "welcome_default")


class JoinRequests:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.tasks: dict[Key, asyncio.Task] = {}
        self.stops: dict[Key, asyncio.Event] = {}
        self.bulk: dict[int, asyncio.Task] = {}

    async def handle_join_request(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        request = update.chat_join_request
        chat = await self.repo.chat(request.chat.id)
        if not chat or chat.kind != "channel":
            return

        tenant_id, user = chat.tenant_id, request.from_user
        await self.repo.incr(tenant_id, "join")
        await self.repo.record_join(tenant_id)
        link_id = await link_id_of(self.repo, tenant_id, getattr(request, "invite_link", None))
        if link_id is not None:
            await self.repo.link_requested(link_id, tenant_id, user.id)
        logger.info(f"JOIN REQUEST | tenant={tenant_id} | user_id={user.id} | @{user.username}")
        if not await self.repo.running(tenant_id):
            await self.repo.add_waiting(chat.chat_id, user.id, tenant_id, user.username)
            return

        key = (chat.chat_id, user.id)
        task = self.tasks.get(key)
        if task and not task.done():
            return

        if await self.repo.enabled(tenant_id, "auto_approve"):
            delay = int(await self.repo.setting(tenant_id, "approve_delay"))
            await self.schedule(context.bot, key, tenant_id, user.username, time.time() + delay)
        else:
            await self.repo.add_waiting(chat.chat_id, user.id, tenant_id, user.username)
        if await self.repo.enabled(tenant_id, "welcome"):
            await self._send_welcome(context.bot, tenant_id, user.id, link_id)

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
            link_id = await link_id_of(self.repo, chat.tenant_id, getattr(member, "invite_link", None))
            await self.repo.link_joined(chat.tenant_id, key[1], link_id)
            await self.repo.remove_waiting(*key)
            if key in self.tasks:
                await self.cancel(key)
        elif was_member and not is_member:
            await self.repo.incr(chat.tenant_id, "left")
            await self.repo.member_left(chat.tenant_id, "channel", key[1])
            await self.repo.link_left(chat.tenant_id, key[1])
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

    def bulk_running(self, tenant_id: int) -> bool:
        task = self.bulk.get(tenant_id)
        return task is not None and not task.done()

    async def approve_all(self, bot: Bot, tenant_id: int, user_id: int) -> int:
        if self.bulk_running(tenant_id):
            return -1
        count = await self.repo.waiting_count(tenant_id)
        if count:
            task = asyncio.create_task(self._approve_all(bot, tenant_id, user_id))
            self.bulk[tenant_id] = task
            task.add_done_callback(lambda finished: self.bulk.pop(tenant_id, None))
        return count

    async def _approve_one(self, bot: Bot, channel_id: int, user_id: int) -> str:
        for _ in range(BULK_ATTEMPTS):
            try:
                await bot.approve_chat_join_request(chat_id=channel_id, user_id=user_id)
                return "approved"
            except RetryAfter as e:
                wait = e.retry_after.total_seconds() if isinstance(e.retry_after, timedelta) else e.retry_after
                await asyncio.sleep(wait + 1)
            except BadRequest:
                return "gone"
            except Forbidden:
                return "forbidden"
            except NetworkError:
                await asyncio.sleep(APPROVE_RETRY_SECONDS)
            except TelegramError as e:
                logger.info(f"Bulk approve of {user_id} in {channel_id} failed: {e}")
                return "failed"
        return "failed"

    async def _approve_all(self, bot: Bot, tenant_id: int, owner_id: int) -> None:
        counts = {"approved": 0, "gone": 0, "failed": 0}
        forbidden = False
        while not forbidden:
            batch = await self.repo.waiting_batch(tenant_id, BULK_BATCH)
            if not batch:
                break
            for channel_id, user_id in batch:
                result = await self._approve_one(bot, channel_id, user_id)
                if result == "forbidden":
                    forbidden = True
                    break
                counts[result] += 1
                if result == "approved":
                    await self.repo.incr(tenant_id, "approved")
                await self.repo.remove_waiting(channel_id, user_id)
        logger.info(f"BULK APPROVE | tenant={tenant_id} | {counts} | forbidden={forbidden}")
        lang = await self.repo.user_lang(owner_id) or "en"
        key = "bulk_no_rights" if forbidden else "bulk_done"
        with contextlib.suppress(TelegramError):
            await bot.send_message(owner_id, t(lang, key, **counts))

    async def stop(self) -> int:
        for task in self.bulk.values():
            task.cancel()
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
            await self.repo.add_waiting(channel_id, user_id, tenant_id, username)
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

    async def _send_welcome(self, bot: Bot, tenant_id: int, user_id: int, link_id: int | None = None) -> None:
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
                reply_markup=await welcome_markup(self.repo, tenant_id, bot, link_id),
            )
            await self.repo.incr(tenant_id, "welcome_sent")
        except TelegramError as e:
            await self.repo.incr(tenant_id, "welcome_failed")
            logger.info(f"Welcome not delivered to {user_id}: {e}")
