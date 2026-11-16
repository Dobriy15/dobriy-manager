import asyncio
import logging
import re
import time
from collections import defaultdict, deque

from telegram import Bot, ChatMember, ChatPermissions, Message, MessageEntity, MessageOriginChannel, Update, User
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from config import (
    ADMIN_CACHE_SECONDS,
    ADMIN_IDS,
    ALLOWED_LINKS,
    CHANNEL_ID,
    FLOOD_MESSAGES,
    FLOOD_SECONDS,
    GROUP_ID,
    MUTE_STEPS,
    REPEAT_LIMIT,
    REPEAT_SECONDS,
    STRIKE_SECONDS,
    VIOLATION_SECONDS,
    VIOLATIONS_BEFORE_MUTE,
)
from storage import Storage

logger = logging.getLogger("joinbot")

LINK_ENTITY_TYPES = [MessageEntity.URL, MessageEntity.TEXT_LINK]
TELEGRAM_LINK_RE = re.compile(r"(?:t|telegram)\.(?:me|dog)/\S+", re.IGNORECASE)
HOMOGLYPHS = str.maketrans("aceopxykmthbё", "асеорхукмтнье")
NON_WORD_RE = re.compile(r"[^\w\s]+")
SPACES_RE = re.compile(r"\s+")
REQUIRED_RIGHTS = {
    "can_delete_messages": "Delete Messages",
    "can_restrict_members": "Ban Users",
}


def normalize(text: str) -> str:
    text = text.lower().translate(HOMOGLYPHS)
    text = NON_WORD_RE.sub(" ", text)
    return SPACES_RE.sub(" ", text).strip()


def display_name(user: User) -> str:
    return f"{user.full_name} (@{user.username})" if user.username else user.full_name


def in_chat(member: ChatMember) -> bool:
    if member.status in (ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER):
        return True
    return member.status == ChatMember.RESTRICTED and bool(getattr(member, "is_member", False))


def _strip_scheme(url: str) -> str:
    url = url.lower().strip()
    url = re.sub(r"^[a-z]+://", "", url)
    return url.removeprefix("www.").rstrip("/")


class Moderator:
    def __init__(self, storage: Storage):
        self.storage = storage
        self.group_id: int | None = GROUP_ID
        self.group_title = ""
        self.channel_title = ""
        self.missing_rights: list[str] = []
        self._allowed_links = [_strip_scheme(link) for link in ALLOWED_LINKS]
        self._stopwords: list[str] = []
        self._admins: set[int] = set()
        self._admins_loaded_at = float("-inf")
        self._admins_lock = asyncio.Lock()
        self._recent: dict[int, deque[tuple[float, int]]] = defaultdict(deque)
        self._texts: dict[int, deque[tuple[float, str, int]]] = defaultdict(deque)
        self._violations: dict[int, deque[float]] = defaultdict(deque)
        self.reload_stopwords()

    def reload_stopwords(self) -> None:
        self._stopwords = [normalize(word) for word in self.storage.stopwords() if normalize(word)]

    async def setup(self, bot: Bot) -> None:
        try:
            channel = await bot.get_chat(CHANNEL_ID)
            self.channel_title = channel.title or ""
            if self.group_id is None:
                self.group_id = channel.linked_chat_id
        except TelegramError as e:
            logger.warning(f"Could not load channel {CHANNEL_ID}: {e}")
        if self.group_id is None:
            logger.warning("Moderation disabled: channel has no linked discussion group and GROUP_ID is not set")
            return
        try:
            self.group_title = (await bot.get_chat(self.group_id)).title or ""
        except TelegramError as e:
            logger.warning(f"Could not load group {self.group_id}: {e}")
        await self.check_rights(bot)

    async def check_rights(self, bot: Bot) -> None:
        try:
            member = await bot.get_chat_member(self.group_id, bot.id)
        except TelegramError as e:
            self.missing_rights = list(REQUIRED_RIGHTS.values())
            logger.warning(f"Could not check bot rights in group {self.group_id}: {e}")
            return

        if member.status != ChatMember.ADMINISTRATOR:
            self.missing_rights = list(REQUIRED_RIGHTS.values())
        else:
            self.missing_rights = [
                title for right, title in REQUIRED_RIGHTS.items() if not getattr(member, right, False)
            ]

        if self.missing_rights:
            logger.warning(f"Moderation limited in group {self.group_label}, missing rights: {', '.join(self.missing_rights)}")
        else:
            logger.info(f"Moderation active in group {self.group_label}")

    @property
    def group_label(self) -> str:
        return f"{self.group_title} ({self.group_id})" if self.group_title else str(self.group_id)

    async def handle_bot_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.group_id and update.my_chat_member.chat.id == self.group_id:
            await self.check_rights(context.bot)

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        if self.group_id is None or member.chat.id != self.group_id:
            return
        was_in, is_in = in_chat(member.old_chat_member), in_chat(member.new_chat_member)
        if not was_in and is_in:
            self.storage.incr("grp_join")
        elif was_in and not is_in:
            self.storage.incr("grp_left")

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if not message or self.group_id is None or message.chat.id != self.group_id:
            return
        if message.is_automatic_forward or message.new_chat_members or message.left_chat_member:
            return

        bot = context.bot
        sender_chat = message.sender_chat
        user = message.from_user
        if update.message and not sender_chat and user and not user.is_bot:
            self.storage.record_message(user.id, display_name(user))

        if not (self.storage.enabled("bot_enabled") and self.storage.enabled("moderation")):
            return

        if sender_chat:
            if sender_chat.id not in (self.group_id, CHANNEL_ID) and self.storage.enabled("mod_channels"):
                await self._punish_channel(bot, message)
            return

        if not user or user.is_bot or await self.is_admin(bot, user.id):
            return

        reason = self._violation(message)
        if reason:
            await self._delete(bot, message, reason)
            self.storage.incr(f"mod_{reason}")
            self.storage.record_violation(user.id, display_name(user))
            limit_reached = self._register(self._violations[user.id], VIOLATION_SECONDS, VIOLATIONS_BEFORE_MUTE)
            if limit_reached and self.storage.enabled("mod_mute"):
                await self._mute(bot, user.id, f"{VIOLATIONS_BEFORE_MUTE} violations")
            return

        if update.message and self.storage.enabled("mod_flood"):
            flood = self._flood_messages(user.id, message)
            if flood:
                await self._delete_many(bot, message.chat.id, flood, user.id)
                self.storage.incr("mod_flood")
                self.storage.record_violation(user.id, display_name(user))
                if self.storage.enabled("mod_mute"):
                    await self._mute(bot, user.id, "flood")

    async def is_admin(self, bot: Bot, user_id: int) -> bool:
        if user_id in ADMIN_IDS:
            return True
        if time.monotonic() - self._admins_loaded_at > ADMIN_CACHE_SECONDS:
            async with self._admins_lock:
                if time.monotonic() - self._admins_loaded_at > ADMIN_CACHE_SECONDS:
                    await self._load_admins(bot)
        return user_id in self._admins

    async def _load_admins(self, bot: Bot) -> None:
        try:
            admins = await bot.get_chat_administrators(self.group_id)
            self._admins = {admin.user.id for admin in admins}
            self._admins_loaded_at = time.monotonic()
        except TelegramError as e:
            logger.warning(f"Could not load group admins: {e}")
            self._admins_loaded_at = time.monotonic() - ADMIN_CACHE_SECONDS + 30

    def _violation(self, message: Message) -> str | None:
        if self.storage.enabled("mod_forwards") and self._has_foreign_forward(message):
            return "forward"
        if self.storage.enabled("mod_links") and self._has_forbidden_link(message):
            return "link"
        if self.storage.enabled("mod_stopwords") and self._has_stopword(message):
            return "stopword"
        return None

    @staticmethod
    def _has_foreign_forward(message: Message) -> bool:
        origin = message.forward_origin
        return isinstance(origin, MessageOriginChannel) and origin.chat.id != CHANNEL_ID

    def _has_forbidden_link(self, message: Message) -> bool:
        return any(not self._is_allowed(link) for link in self._links(message))

    def _is_allowed(self, link: str) -> bool:
        link = _strip_scheme(link)
        return any(link == allowed or link.startswith(allowed + "/") or link.startswith(allowed + "?")
                   for allowed in self._allowed_links)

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

    def _has_stopword(self, message: Message) -> bool:
        text = normalize(" ".join(filter(None, (message.text, message.caption))))
        if not text:
            return False
        padded = f" {text} "
        return any(f" {word}" in padded for word in self._stopwords)

    def _flood_messages(self, user_id: int, message: Message) -> list[int]:
        now = time.monotonic()
        recent = self._recent[user_id]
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
        history = self._texts[user_id]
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
            logger.info(f"MOD DELETE | {reason} | user_id={user.id if user else None} | msg={message.message_id}")
        except TelegramError as e:
            logger.warning(f"Could not delete message {message.message_id} ({reason}): {e}")

    async def _delete_many(self, bot: Bot, chat_id: int, message_ids: list[int], user_id: int) -> None:
        try:
            await bot.delete_messages(chat_id=chat_id, message_ids=message_ids)
            logger.info(f"MOD DELETE | flood | user_id={user_id} | {len(message_ids)} messages")
        except TelegramError as e:
            logger.warning(f"Could not delete flood messages of user_id={user_id}: {e}")

    async def _mute(self, bot: Bot, user_id: int, reason: str) -> None:
        strikes = self.storage.add_strike(user_id, STRIKE_SECONDS)
        duration = MUTE_STEPS[min(strikes, len(MUTE_STEPS)) - 1]
        try:
            await bot.restrict_chat_member(
                chat_id=self.group_id,
                user_id=user_id,
                permissions=ChatPermissions.no_permissions(),
                until_date=int(time.time()) + duration,
            )
            self.storage.incr("mod_mute")
            logger.info(f"MOD MUTE | {reason} | user_id={user_id} | {duration // 60} min | strike {strikes}")
        except TelegramError as e:
            logger.warning(f"Could not mute user_id={user_id}: {e}")

    async def _punish_channel(self, bot: Bot, message: Message) -> None:
        await self._delete(bot, message, "channel")
        self.storage.incr("mod_channel")
        try:
            await bot.ban_chat_sender_chat(chat_id=self.group_id, sender_chat_id=message.sender_chat.id)
            logger.info(f"MOD BAN CHANNEL | chat_id={message.sender_chat.id} | @{message.sender_chat.username}")
        except TelegramError as e:
            logger.warning(f"Could not ban sender chat {message.sender_chat.id}: {e}")
