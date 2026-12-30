import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from html import escape

from telegram import Bot, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import RAID_JOINS, RAID_LOCK_SECONDS, RAID_WINDOW
from dobriy.i18n import t
from dobriy.moderation import in_chat
from dobriy.repo import ChatRef, Repo
from dobriy.tenants import Tenants

logger = logging.getLogger("dobriy")

CHECK_INTERVAL = 15
FALLBACK_PERMISSIONS = ChatPermissions(
    can_send_messages=True,
    can_send_audios=True,
    can_send_documents=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_voice_notes=True,
    can_send_polls=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
    can_invite_users=True,
)


async def raid_active(repo: Repo, tenant_id: int) -> bool:
    return float(await repo.setting(tenant_id, "raid_until") or 0) > time.time()


async def saved_permissions(repo: Repo, tenant_id: int) -> ChatPermissions | None:
    raw = await repo.setting(tenant_id, "raid_permissions")
    return ChatPermissions.de_json(json.loads(raw), None) if raw else None


class AntiRaid:
    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants
        self.joins: dict[int, deque] = {}

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        chat = await self.repo.chat(member.chat.id)
        if not chat or chat.kind != "group":
            return
        if in_chat(member.old_chat_member) or not in_chat(member.new_chat_member):
            return
        if member.new_chat_member.user.is_bot:
            return
        if not (await self.repo.running(chat.tenant_id) and await self.repo.enabled(chat.tenant_id, "antiraid")):
            return
        now = time.monotonic()
        window = self.joins.setdefault(chat.chat_id, deque())
        window.append(now)
        while window and now - window[0] > RAID_WINDOW:
            window.popleft()
        if len(window) >= RAID_JOINS:
            window.clear()
            await self.lock(context.bot, chat)

    async def lock(self, bot: Bot, chat: ChatRef) -> None:
        tenant_id = chat.tenant_id
        until = time.time() + RAID_LOCK_SECONDS
        if await raid_active(self.repo, tenant_id):
            await self.repo.set_setting(tenant_id, "raid_until", str(until))
            return
        try:
            permissions = (await bot.get_chat(chat.chat_id)).permissions or FALLBACK_PERMISSIONS
            await bot.set_chat_permissions(chat.chat_id, ChatPermissions.no_permissions())
        except TelegramError as e:
            logger.warning(f"Raid lock failed in {chat.chat_id}: {e}")
            return
        await self.repo.set_setting(tenant_id, "raid_permissions", json.dumps(permissions.to_dict()))
        await self.repo.set_setting(tenant_id, "raid_until", str(until))
        await self.repo.incr(tenant_id, "raid")
        logger.warning(f"RAID LOCK | tenant={tenant_id} | chat={chat.chat_id}")
        minutes = RAID_LOCK_SECONDS // 60
        audience = await self.repo.setting(tenant_id, "lang")
        with contextlib.suppress(TelegramError):
            await bot.send_message(chat.chat_id, t(audience, "raid_chat_locked", minutes=minutes))
        owner_id = await self.repo.owner_of(tenant_id)
        lang = await self.tenants.lang_of(owner_id)
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton(t(lang, "btn_raid_off"), callback_data=f"t{tenant_id}:raidoff")]]
        )
        with contextlib.suppress(TelegramError):
            await bot.send_message(
                owner_id,
                t(lang, "raid_owner", title=escape(chat.title), minutes=minutes, joins=RAID_JOINS, window=RAID_WINDOW),
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )

    async def unlock(self, bot: Bot, tenant_id: int) -> bool:
        group = (await self.repo.chats_of(tenant_id)).get("group")
        permissions = await saved_permissions(self.repo, tenant_id) or FALLBACK_PERMISSIONS
        await self.repo.set_setting(tenant_id, "raid_until", "0")
        await self.repo.set_setting(tenant_id, "raid_permissions", "")
        if group is None:
            return False
        try:
            await bot.set_chat_permissions(group.chat_id, permissions, use_independent_chat_permissions=True)
        except TelegramError as e:
            logger.warning(f"Raid unlock failed in {group.chat_id}: {e}")
            return False
        logger.info(f"RAID UNLOCK | tenant={tenant_id} | chat={group.chat_id}")
        audience = await self.repo.setting(tenant_id, "lang")
        with contextlib.suppress(TelegramError):
            await bot.send_message(group.chat_id, t(audience, "raid_chat_unlocked"))
        return True

    async def unlock_due(self, bot: Bot) -> int:
        count = 0
        now = time.time()
        for chat in await self.repo.all_chats():
            if chat.kind != "group":
                continue
            until = float(await self.repo.setting(chat.tenant_id, "raid_until") or 0)
            if 0 < until <= now:
                count += int(await self.unlock(bot, chat.tenant_id))
        return count

    async def loop(self, bot: Bot) -> None:
        while True:
            try:
                await self.unlock_due(bot)
            except Exception:
                logger.exception("Raid unlock check failed")
            await asyncio.sleep(CHECK_INTERVAL)
