import asyncio
import logging
import time
from datetime import timedelta

from telegram import Bot, ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import ContextTypes

from config import APPROVE_ATTEMPTS, APPROVE_RETRY_SECONDS, CHANNEL_ID, KICK_URL, VIDEO_NOTE_FILE_ID
from storage import Storage

logger = logging.getLogger("joinbot")

ACTIVE_STATUSES = {ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER}
WELCOME_TEXT = "НО СНАЧАЛА ПОДПИШИСЬ НА КИК 👇"


class JoinRequests:
    def __init__(self, storage: Storage):
        self.storage = storage
        self.tasks: dict[int, asyncio.Task] = {}
        self.stops: dict[int, asyncio.Event] = {}

    async def handle_join_request(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        request = update.chat_join_request
        if request.chat.id != CHANNEL_ID:
            return

        user = request.from_user
        self.storage.incr("join")
        logger.info(f"JOIN REQUEST | user_id={user.id} | @{user.username}")

        if not self.storage.enabled("bot_enabled"):
            logger.info(f"Bot paused, request of user_id={user.id} left for manual review")
            return

        task = self.tasks.get(user.id)
        if task and not task.done():
            logger.info(f"Request already pending for user_id={user.id}, approve already scheduled")
            return

        if self.storage.enabled("auto_approve"):
            delay = int(self.storage.setting("approve_delay"))
            self.schedule(context.bot, user.id, user.username, time.time() + delay)
        if self.storage.enabled("welcome"):
            await self._send_welcome(context.bot, user.id)

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        if member.chat.id != CHANNEL_ID:
            return

        was_member = member.old_chat_member.status in ACTIVE_STATUSES
        is_member = member.new_chat_member.status in ACTIVE_STATUSES
        user_id = member.new_chat_member.user.id

        if not was_member and is_member:
            if user_id in self.tasks:
                self.cancel(user_id)
            logger.info(f"MEMBER JOINED | user_id={user_id}")
        elif was_member and not is_member:
            self.storage.incr("left")
            self.cancel(user_id)
            logger.info(f"MEMBER LEFT | user_id={user_id}")

    def schedule(self, bot: Bot, user_id: int, username: str | None, approve_at: float) -> None:
        self.storage.add_pending(user_id, username, approve_at)
        stop = asyncio.Event()
        task = asyncio.create_task(self._approve_later(bot, user_id, username, approve_at, stop))
        self.tasks[user_id] = task
        self.stops[user_id] = stop

        def cleanup(finished: asyncio.Task, uid: int = user_id) -> None:
            if self.tasks.get(uid) is finished:
                del self.tasks[uid]
                self.stops.pop(uid, None)

        task.add_done_callback(cleanup)

    def cancel(self, user_id: int) -> None:
        stop = self.stops.pop(user_id, None)
        if stop:
            stop.set()
        self.tasks.pop(user_id, None)
        self.storage.remove_pending(user_id)

    def restore(self, bot: Bot) -> int:
        pending = self.storage.all_pending()
        for user_id, username, approve_at in pending:
            self.schedule(bot, user_id, username, approve_at)
        return len(pending)

    async def stop(self) -> int:
        running = [task for task in self.tasks.values() if not task.done()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        return len(running)

    async def _approve_later(
        self, bot: Bot, user_id: int, username: str | None, approve_at: float, stop: asyncio.Event
    ) -> None:
        if await self._stopped_within(stop, approve_at - time.time()):
            return

        if not (self.storage.enabled("bot_enabled") and self.storage.enabled("auto_approve")):
            logger.info(f"Auto-approve is off, request of user_id={user_id} left for manual review")
            self.storage.remove_pending(user_id)
            return

        for attempt in range(1, APPROVE_ATTEMPTS + 1):
            try:
                await bot.approve_chat_join_request(chat_id=CHANNEL_ID, user_id=user_id)
                self.storage.incr("approved")
                logger.info(f"APPROVED | user_id={user_id} | @{username}")
                break
            except RetryAfter as e:
                wait = e.retry_after.total_seconds() if isinstance(e.retry_after, timedelta) else e.retry_after
                logger.warning(f"Flood control on approve user_id={user_id}, waiting {wait:.0f}s")
                await asyncio.sleep(wait + 1)
            except BadRequest as e:
                self.storage.incr("approve_failed")
                logger.info(f"Could not approve user_id={user_id}: {e}")
                break
            except NetworkError as e:
                logger.warning(f"Network error on approve user_id={user_id} (attempt {attempt}): {e}")
                if await self._stopped_within(stop, APPROVE_RETRY_SECONDS * attempt):
                    return
            except TelegramError as e:
                self.storage.incr("approve_failed")
                logger.warning(f"Could not approve user_id={user_id}: {e}")
                break
            except Exception:
                self.storage.incr("approve_failed")
                logger.exception(f"Unexpected error on approve user_id={user_id}")
                break
        else:
            logger.error(f"Could not approve user_id={user_id} after {APPROVE_ATTEMPTS} attempts, will retry after restart")
            return

        self.storage.remove_pending(user_id)

    @staticmethod
    async def _stopped_within(stop: asyncio.Event, seconds: float) -> bool:
        if seconds <= 0:
            return stop.is_set()
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def _send_welcome(self, bot: Bot, user_id: int) -> None:
        if VIDEO_NOTE_FILE_ID:
            try:
                await bot.send_video_note(chat_id=user_id, video_note=VIDEO_NOTE_FILE_ID)
            except Forbidden:
                self.storage.incr("welcome_failed")
                logger.info(f"User {user_id} blocked the bot / closed DMs")
                return
            except TelegramError as e:
                logger.info(f"Video note not delivered to {user_id}: {e}")

        try:
            await bot.send_message(
                chat_id=user_id,
                text=WELCOME_TEXT,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🟢 Kick", url=KICK_URL)]]),
            )
        except Forbidden:
            self.storage.incr("welcome_failed")
            logger.info(f"User {user_id} blocked the bot / closed DMs")
        except TelegramError as e:
            self.storage.incr("welcome_failed")
            logger.warning(f"Message not delivered to {user_id}: {e}")
