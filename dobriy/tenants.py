import logging
from html import escape

from telegram import Bot, Chat, ChatMember, Update
from telegram.constants import ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import OWNER_IDS
from dobriy.i18n import default_stopwords, pick_language, t
from dobriy.metrics import CONNECTED_CHATS
from dobriy.repo import ChatRef, Repo

logger = logging.getLogger("dobriy")

REQUIRED_RIGHTS = {
    "channel": ("can_invite_users",),
    "group": ("can_delete_messages", "can_restrict_members"),
    "vip": ("can_invite_users", "can_restrict_members"),
    "paid": ("can_invite_users",),
}
LEVELS = {"owner": 3, "editor": 2, "moderator": 1}
RIGHT_KEYS = {
    "can_invite_users": "right_invite",
    "can_delete_messages": "right_delete",
    "can_restrict_members": "right_restrict",
}
ACTIVE = {ChatMember.ADMINISTRATOR, ChatMember.MEMBER, ChatMember.OWNER}


def chat_kind(chat: Chat) -> str | None:
    if chat.type == ChatType.CHANNEL:
        return "channel"
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        return "group"
    return None


class Tenants:
    def __init__(self, repo: Repo):
        self.repo = repo
        self.missing: dict[int, list[str]] = {}

    async def lang_of(self, user_id: int, telegram_code: str | None = None) -> str:
        return await self.repo.user_lang(user_id) or pick_language(telegram_code)

    async def role_of(self, user_id: int, tenant_id: int) -> str | None:
        owner = await self.repo.owner_of(tenant_id)
        if owner is None:
            return None
        if user_id in OWNER_IDS or owner == user_id:
            return "owner"
        return await self.repo.team_role(tenant_id, user_id)

    async def can_manage(self, user_id: int, tenant_id: int) -> bool:
        return await self.role_of(user_id, tenant_id) is not None

    async def level(self, user_id: int, tenant_id: int) -> int:
        return LEVELS.get(await self.role_of(user_id, tenant_id) or "", 0)

    async def managers(self, tenant_id: int, level: int = 1) -> list[int]:
        owner = await self.repo.owner_of(tenant_id)
        team = [row.user_id for row in await self.repo.team_of(tenant_id) if LEVELS.get(row.role, 0) >= level]
        return ([owner] if owner else []) + team

    async def handle_bot_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        change = update.my_chat_member
        kind = chat_kind(change.chat)
        if kind is None:
            return
        user = change.from_user
        added = change.new_chat_member.status in ACTIVE
        known = await self.repo.chat(change.chat.id)

        if not added:
            if known:
                await self.repo.detach_chat(change.chat.id)
                await self.refresh_gauge()
                self.missing.pop(change.chat.id, None)
                await self._notify(context.bot, known.tenant_id, "chat_removed", title=change.chat.title or "")
                logger.info(f"CHAT REMOVED | tenant={known.tenant_id} | {kind} {change.chat.id}")
            return

        if known:
            await self.check_rights(context.bot, known)
            if known.chat_id in self.missing:
                await self._notify(
                    context.bot,
                    known.tenant_id,
                    "rights_missing",
                    title=known.title,
                    rights=await self._rights_text(known),
                )
            return

        if user is None or user.is_bot:
            return
        tenant_id = await self._tenant_for(context.bot, user.id, user.language_code, change.chat, kind)
        await self.repo.attach_chat(tenant_id, change.chat.id, kind, change.chat.title or "")
        await self.refresh_gauge()
        ref = await self.repo.chat(change.chat.id)
        await self.check_rights(context.bot, ref)
        logger.info(f"CHAT ADDED | tenant={tenant_id} | {kind} {change.chat.id} | by {user.id}")

        key = "channel_connected" if kind == "channel" else "group_connected"
        await self._notify(context.bot, tenant_id, key, title=ref.title)
        if ref.chat_id in self.missing:
            await self._notify(
                context.bot, tenant_id, "rights_missing", title=ref.title, rights=await self._rights_text(ref)
            )

    async def _tenant_for(self, bot: Bot, user_id: int, code: str | None, chat: Chat, kind: str) -> int:
        linked = await self._linked_chat(bot, chat.id)
        if linked:
            partner = await self.repo.chat(linked)
            if partner and await self.repo.owner_of(partner.tenant_id) == user_id:
                return partner.tenant_id

        for tenant_id in await self.repo.tenants_of(user_id):
            if kind not in await self.repo.chats_of(tenant_id):
                return tenant_id

        lang = await self.lang_of(user_id, code)
        tenant_id = await self.repo.create_tenant(user_id, default_stopwords(lang))
        await self.repo.set_setting(tenant_id, "lang", lang)
        return tenant_id

    @staticmethod
    async def _linked_chat(bot: Bot, chat_id: int) -> int | None:
        try:
            return (await bot.get_chat(chat_id)).linked_chat_id
        except TelegramError as e:
            logger.warning(f"Could not load chat {chat_id}: {e}")
            return None

    async def check_rights(self, bot: Bot, ref: ChatRef) -> list[str]:
        required = REQUIRED_RIGHTS[ref.kind]
        try:
            member = await bot.get_chat_member(ref.chat_id, bot.id)
        except TelegramError as e:
            logger.warning(f"Could not check rights in {ref.chat_id}: {e}")
            missing = list(required)
        else:
            if member.status != ChatMember.ADMINISTRATOR:
                missing = list(required)
            else:
                missing = [right for right in required if not getattr(member, right, False)]
        if missing:
            self.missing[ref.chat_id] = missing
        else:
            self.missing.pop(ref.chat_id, None)
        return missing

    async def _rights_text(self, ref: ChatRef) -> str:
        lang = await self.repo.setting(ref.tenant_id, "lang")
        return ", ".join(t(lang, RIGHT_KEYS[right]) for right in self.missing.get(ref.chat_id, []))

    async def missing_text(self, lang: str, chat_id: int) -> str:
        return ", ".join(t(lang, RIGHT_KEYS[right]) for right in self.missing.get(chat_id, []))

    async def _notify(self, bot: Bot, tenant_id: int, key: str, **values) -> None:
        owner = await self.repo.owner_of(tenant_id)
        if owner is None:
            return
        lang = await self.lang_of(owner)
        safe = {name: escape(str(value)) for name, value in values.items()}
        try:
            await bot.send_message(owner, t(lang, key, **safe), parse_mode=ParseMode.HTML)
        except TelegramError as e:
            logger.info(f"Could not notify owner {owner}: {e}")

    async def restore_rights(self, bot: Bot, refs: list[ChatRef]) -> None:
        for ref in refs:
            await self.check_rights(bot, ref)
        await self.refresh_gauge()

    async def refresh_gauge(self) -> None:
        chats = await self.repo.all_chats()
        for kind in ("channel", "group"):
            CONNECTED_CHATS.labels(kind).set(sum(1 for ref in chats if ref.kind == kind))
