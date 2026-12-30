import asyncio
import logging
import re
import time
from collections import defaultdict, deque

from telegram import Bot, ChatMember, ChatPermissions, Message, MessageEntity, MessageOriginChannel, Update, User
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import (
    ADMIN_CACHE_SECONDS,
    FLOOD_MESSAGES,
    FLOOD_SECONDS,
    MUTE_STEPS,
    REPEAT_LIMIT,
    REPEAT_SECONDS,
    STRIKE_SECONDS,
    VIOLATION_SECONDS,
    VIOLATIONS_BEFORE_MUTE,
)
from dobriy.repo import ChatRef, Repo

logger = logging.getLogger("dobriy")

LINK_ENTITY_TYPES = [MessageEntity.URL, MessageEntity.TEXT_LINK]
TELEGRAM_LINK_RE = re.compile(r"(?:t|telegram)\.(?:me|dog)/\S+", re.IGNORECASE)
HOMOGLYPHS = str.maketrans("aceopxykmthbё", "асеорхукмтнье")
NON_WORD_RE = re.compile(r"[^\w\s]+")
SPACES_RE = re.compile(r"\s+")


def normalize(text: str) -> str:
    text = text.lower().translate(HOMOGLYPHS)
    text = NON_WORD_RE.sub(" ", text)
    return SPACES_RE.sub(" ", text).strip()


def strip_scheme(url: str) -> str:
    url = re.sub(r"^[a-z]+://", "", url.lower().strip())
    return url.removeprefix("www.").rstrip("/")


def display_name(user: User) -> str:
    return f"{user.full_name} (@{user.username})" if user.username else user.full_name


def in_chat(member: ChatMember) -> bool:
    if member.status in (ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER):
        return True
    return member.status == ChatMember.RESTRICTED and bool(getattr(member, "is_member", False))


class Moderator:
    def __init__(self, repo: Repo):
        self.repo = repo
        self._stopwords: dict[int, list[str]] = {}
        self._admins: dict[int, tuple[set[int], float]] = {}
        self._admin_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._recent: dict[tuple[int, int], deque[tuple[float, int]]] = defaultdict(deque)
        self._texts: dict[tuple[int, int], deque[tuple[float, str, int]]] = defaultdict(deque)
        self._violations: dict[tuple[int, int], deque[float]] = defaultdict(deque)

    def forget_stopwords(self, tenant_id: int) -> None:
        self._stopwords.pop(tenant_id, None)

    def forget_admins(self, chat_id: int) -> None:
        self._admins.pop(chat_id, None)

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        chat = await self.repo.chat(member.chat.id)
        if not chat or chat.kind != "group":
            return
        if member.old_chat_member.status != member.new_chat_member.status:
            self.forget_admins(chat.chat_id)
        was_in, is_in = in_chat(member.old_chat_member), in_chat(member.new_chat_member)
        user_id = member.new_chat_member.user.id
        if not was_in and is_in:
            await self.repo.incr(chat.tenant_id, "grp_join")
            await self.repo.member_joined(chat.tenant_id, "group", user_id)
        elif was_in and not is_in:
            await self.repo.incr(chat.tenant_id, "grp_left")
            await self.repo.member_left(chat.tenant_id, "group", user_id)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if not message:
            return
        chat = await self.repo.chat(message.chat.id)
        if not chat or chat.kind != "group":
            return
        if message.is_automatic_forward or message.new_chat_members or message.left_chat_member:
            return

        tenant_id, bot = chat.tenant_id, context.bot
        sender_chat, user = message.sender_chat, message.from_user
        if update.message and not sender_chat and user and not user.is_bot:
            await self.repo.record_message(tenant_id, user.id, display_name(user))

        if not (await self.repo.running(tenant_id) and await self.repo.enabled(tenant_id, "moderation")):
            return

        channel = (await self.repo.chats_of(tenant_id)).get("channel")
        if sender_chat:
            own = {chat.chat_id, channel.chat_id if channel else None}
            if sender_chat.id not in own and await self.repo.enabled(tenant_id, "mod_channels"):
                await self._punish_channel(bot, chat, message)
            return

        if not user or user.is_bot or await self.is_admin(bot, chat.chat_id, user.id):
            return

        reason = await self._violation(chat, channel, message)
        if reason:
            await self._delete(bot, message, reason)
            await self.repo.incr(tenant_id, f"mod_{reason}")
            await self.repo.record_violation(tenant_id, user.id, display_name(user))
            key = (chat.chat_id, user.id)
            limit_reached = self._register(self._violations[key], VIOLATION_SECONDS, VIOLATIONS_BEFORE_MUTE)
            if limit_reached and await self.repo.enabled(tenant_id, "mod_mute"):
                await self._mute(bot, chat, user.id, f"{VIOLATIONS_BEFORE_MUTE} violations")
            return

        if update.message and await self.repo.enabled(tenant_id, "mod_flood"):
            flood = self._flood_messages((chat.chat_id, user.id), message)
            if flood:
                await self._delete_many(bot, chat.chat_id, flood, user.id)
                await self.repo.incr(tenant_id, "mod_flood")
                await self.repo.record_violation(tenant_id, user.id, display_name(user))
                if await self.repo.enabled(tenant_id, "mod_mute"):
                    await self._mute(bot, chat, user.id, "flood")

    async def is_admin(self, bot: Bot, chat_id: int, user_id: int) -> bool:
        cached = self._admins.get(chat_id)
        if cached is None or time.monotonic() - cached[1] > ADMIN_CACHE_SECONDS:
            async with self._admin_locks[chat_id]:
                cached = self._admins.get(chat_id)
                if cached is None or time.monotonic() - cached[1] > ADMIN_CACHE_SECONDS:
                    cached = await self._load_admins(bot, chat_id)
        return user_id in cached[0]

    async def _load_admins(self, bot: Bot, chat_id: int) -> tuple[set[int], float]:
        try:
            admins = await bot.get_chat_administrators(chat_id)
            entry = ({admin.user.id for admin in admins}, time.monotonic())
        except TelegramError as e:
            logger.warning(f"Could not load admins of {chat_id}: {e}")
            entry = (self._admins.get(chat_id, (set(), 0.0))[0], time.monotonic() - ADMIN_CACHE_SECONDS + 30)
        self._admins[chat_id] = entry
        return entry

    async def _violation(self, chat: ChatRef, channel: ChatRef | None, message: Message) -> str | None:
        tenant_id = chat.tenant_id
        if await self.repo.enabled(tenant_id, "mod_forwards") and self._foreign_forward(message, channel):
            return "forward"
        if await self.repo.enabled(tenant_id, "mod_links") and await self._forbidden_link(tenant_id, message):
            return "link"
        if await self.repo.enabled(tenant_id, "mod_stopwords") and await self._has_stopword(tenant_id, message):
            return "stopword"
        return None

    @staticmethod
    def _foreign_forward(message: Message, channel: ChatRef | None) -> bool:
        origin = message.forward_origin
        return isinstance(origin, MessageOriginChannel) and (channel is None or origin.chat.id != channel.chat_id)

    async def _forbidden_link(self, tenant_id: int, message: Message) -> bool:
        links = self._links(message)
        if not links:
            return False
        allowed = [strip_scheme(link) for link in await self.repo.json_setting(tenant_id, "allowed_links")]
        allowed += [strip_scheme(button["url"]) for button in await self.repo.json_setting(tenant_id, "buttons")]
        return any(not self._is_allowed(link, allowed) for link in links)

    @staticmethod
    def _is_allowed(link: str, allowed: list[str]) -> bool:
        link = strip_scheme(link)
        return any(link == a or link.startswith(a + "/") or link.startswith(a + "?") for a in allowed)

    @staticmethod
    def _links(message: Message) -> list[str]:
        links: list[str] = []
        for entity, text in message.parse_entities(LINK_ENTITY_TYPES).items():
            links.append(entity.url or text)
        for entity, text in message.parse_caption_entities(LINK_ENTITY_TYPES).items():
            links.append(entity.url or text)
        for text in (message.text, message.caption):
            if text:
                links.extend(TELEGRAM_LINK_RE.findall(text))
        if message.reply_markup:
            for row in message.reply_markup.inline_keyboard:
                links.extend(button.url for button in row if button.url)
        return links

    async def _has_stopword(self, tenant_id: int, message: Message) -> bool:
        text = normalize(" ".join(filter(None, (message.text, message.caption))))
        if not text:
            return False
        if tenant_id not in self._stopwords:
            self._stopwords[tenant_id] = [w for w in map(normalize, await self.repo.stopwords(tenant_id)) if w]
        padded = f" {text} "
        return any(f" {word}" in padded for word in self._stopwords[tenant_id])

    def _flood_messages(self, key: tuple[int, int], message: Message) -> list[int]:
        now = time.monotonic()
        recent = self._recent[key]
        recent.append((now, message.message_id))
        while recent and now - recent[0][0] > FLOOD_SECONDS:
            recent.popleft()
        if len(recent) > FLOOD_MESSAGES:
            flood = [message_id for _, message_id in recent]
            recent.clear()
            return flood

        text = normalize(message.text or message.caption or "")
        if not text:
            return []
        history = self._texts[key]
        history.append((now, text, message.message_id))
        while history and now - history[0][0] > REPEAT_SECONDS:
            history.popleft()
        repeats = [message_id for _, previous, message_id in history if previous == text]
        if len(repeats) >= REPEAT_LIMIT:
            history.clear()
            return repeats
        return []

    @staticmethod
    def _register(events: deque[float], window: float, limit: int) -> bool:
        now = time.monotonic()
        events.append(now)
        while events and now - events[0] > window:
            events.popleft()
        if len(events) >= limit:
            events.clear()
            return True
        return False

    async def _delete(self, bot: Bot, message: Message, reason: str) -> None:
        try:
            await bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
            user = message.from_user
            logger.info(f"MOD DELETE | {reason} | chat={message.chat.id} | user_id={user.id if user else None}")
        except TelegramError as e:
            logger.warning(f"Could not delete message {message.message_id} in {message.chat.id}: {e}")

    async def _delete_many(self, bot: Bot, chat_id: int, message_ids: list[int], user_id: int) -> None:
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=message_ids)
            logger.info(f"MOD DELETE | flood | chat={chat_id} | user_id={user_id} | {len(message_ids)} messages")
        except TelegramError as e:
            logger.warning(f"Could not delete flood of user_id={user_id} in {chat_id}: {e}")

    async def _mute(self, bot: Bot, chat: ChatRef, user_id: int, reason: str) -> None:
        strikes = await self.repo.add_strike(chat.tenant_id, user_id, STRIKE_SECONDS)
        duration = MUTE_STEPS[min(strikes, len(MUTE_STEPS)) - 1]
        try:
            await bot.restrict_chat_member(
                chat_id=chat.chat_id,
                user_id=user_id,
                permissions=ChatPermissions.no_permissions(),
                until_date=int(time.time()) + duration,
            )
            await self.repo.incr(chat.tenant_id, "mod_mute")
            logger.info(f"MOD MUTE | {reason} | chat={chat.chat_id} | user_id={user_id} | {duration // 60} min")
        except TelegramError as e:
            logger.warning(f"Could not mute user_id={user_id} in {chat.chat_id}: {e}")

    async def _punish_channel(self, bot: Bot, chat: ChatRef, message: Message) -> None:
        await self._delete(bot, message, "channel")
        await self.repo.incr(chat.tenant_id, "mod_channel")
        try:
            await bot.ban_chat_sender_chat(chat_id=chat.chat_id, sender_chat_id=message.sender_chat.id)
        except TelegramError as e:
            logger.warning(f"Could not ban sender chat {message.sender_chat.id} in {chat.chat_id}: {e}")
