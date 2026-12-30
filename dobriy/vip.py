import asyncio
import contextlib
import logging
import time
from html import escape

from telegram import (
    Bot,
    ChatAdministratorRights,
    ChatMember,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestChat,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import VIP_CHECK_SECONDS, VIP_INVITE_SECONDS
from dobriy.i18n import t
from dobriy.moderation import in_chat
from dobriy.platforms import Clients, PlatformError, Vault
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, fmt

logger = logging.getLogger("dobriy")

VIP_PREFIX = "vip:"
PENDING_SECONDS = 600
REQUEST_CHANNEL, REQUEST_GROUP = 71, 72
MAX_FAILURES = 3
POLL_MIN = 2.0
BOT_RIGHTS = ChatAdministratorRights(
    is_anonymous=False,
    can_manage_chat=True,
    can_delete_messages=False,
    can_manage_video_chats=False,
    can_restrict_members=True,
    can_promote_members=False,
    can_change_info=False,
    can_invite_users=True,
    can_post_stories=False,
    can_edit_stories=False,
    can_delete_stories=False,
)


class Vip:
    LEVEL = 3
    ACTIONS = ("vpsel", "vpdel")
    SCREENS = ("vp",)
    FIELDS = ()

    def __init__(self, repo: Repo, tenants: Tenants, clients: Clients, vault: Vault | None = None):
        self.repo = repo
        self.tenants = tenants
        self.clients = clients
        self.vault = vault or Vault()
        self.waiting: dict[tuple[int, int], asyncio.Task] = {}

    @property
    def enabled(self) -> bool:
        return self.clients.twitch.enabled and self.vault.fernet is not None

    async def _twitch_account(self, tenant_id: int):
        return next((a for a in await self.repo.platforms_of(tenant_id) if a.platform == "twitch"), None)

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        p = f"t{tenant_id}:"
        chats = await self.repo.chats_of(tenant_id)
        twitch = await self._twitch_account(tenant_id)
        lines = [f"<b>{t(lang, 'vp_title')}</b>", "", t(lang, "vp_intro"), ""]
        rows = []
        if not self.enabled:
            lines.append(t(lang, "pf_disabled", platform="Twitch"))
        elif twitch is None:
            lines.append(t(lang, "vp_need_twitch"))
            rows.append([button(t(lang, "btn_platforms"), p + "pf")])
        else:
            lines.append(t(lang, "vp_twitch", login=escape(twitch.handle)))
            vip = chats.get("vip")
            if vip is None:
                lines.append(t(lang, "vp_no_chat"))
                rows.append([button(t(lang, "btn_vp_select"), p + "vpsel")])
            else:
                members = await self.repo.vip_members(tenant_id, "active")
                link = f"https://t.me/{bot.username}?start=vip{tenant_id}"
                lines += [
                    t(lang, "vp_chat", title=escape(vip.title)),
                    t(lang, "vp_members", n=fmt(len(members))),
                    "",
                    t(lang, "vp_link"),
                    f"<code>{link}</code>",
                ]
                rows.append([button(t(lang, "btn_vp_change"), p + "vpsel"), button(t(lang, "btn_vp_off"), p + "vpdel")])
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name = action.partition(":")[0]
        if name == "vpdel":
            vip = (await self.repo.chats_of(tenant_id)).get("vip")
            if vip:
                await self.repo.detach_chat(vip.chat_id)
            return t(lang, "vp_removed"), "vp"
        if name == "vpsel":
            context.user_data["vip_pending"] = {"tenant": tenant_id, "at": time.time()}
            keyboard = ReplyKeyboardMarkup(
                [
                    [
                        KeyboardButton(
                            t(lang, "btn_vp_pick_group"),
                            request_chat=KeyboardButtonRequestChat(
                                REQUEST_GROUP,
                                chat_is_channel=False,
                                bot_administrator_rights=BOT_RIGHTS,
                                user_administrator_rights=BOT_RIGHTS,
                            ),
                        ),
                        KeyboardButton(
                            t(lang, "btn_vp_pick_channel"),
                            request_chat=KeyboardButtonRequestChat(
                                REQUEST_CHANNEL,
                                chat_is_channel=True,
                                bot_administrator_rights=BOT_RIGHTS,
                                user_administrator_rights=BOT_RIGHTS,
                            ),
                        ),
                    ]
                ],
                resize_keyboard=True,
                one_time_keyboard=True,
            )
            await context.bot.send_message(user_id, t(lang, "vp_pick"), reply_markup=keyboard)
            return "", "vp"
        return "", "vp"

    def pending_tenant(self, user_data: dict) -> int | None:
        pending = user_data.get("vip_pending")
        if pending and time.time() - pending["at"] < PENDING_SECONDS:
            return pending["tenant"]
        return None

    async def attach(self, bot: Bot, user_id: int, tenant_id: int, chat_id: int, title: str) -> None:
        await self.repo.attach_chat(tenant_id, chat_id, "vip", title)
        lang = await self.tenants.lang_of(user_id)
        logger.info(f"VIP CHAT | tenant={tenant_id} | chat={chat_id}")
        with contextlib.suppress(TelegramError):
            await bot.send_message(
                user_id,
                t(lang, "vp_connected", title=escape(title)),
                parse_mode=ParseMode.HTML,
                reply_markup=ReplyKeyboardRemove(),
            )
            text, keyboard = await self.render(bot, tenant_id, lang, "vp")
            await bot.send_message(user_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard)

    async def handle_chat_shared(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        shared = update.message.chat_shared
        user_id = update.effective_user.id
        tenant_id = self.pending_tenant(context.user_data)
        if tenant_id is None or not await self.tenants.can_manage(user_id, tenant_id):
            return
        context.user_data.pop("vip_pending", None)
        try:
            chat = await context.bot.get_chat(shared.chat_id)
            member = await context.bot.get_chat_member(shared.chat_id, context.bot.id)
        except TelegramError:
            lang = await self.tenants.lang_of(user_id)
            await update.message.reply_text(t(lang, "vp_not_admin"), reply_markup=ReplyKeyboardRemove())
            return
        if member.status != ChatMember.ADMINISTRATOR:
            lang = await self.tenants.lang_of(user_id)
            await update.message.reply_text(t(lang, "vp_not_admin"), reply_markup=ReplyKeyboardRemove())
            return
        await self.attach(context.bot, user_id, tenant_id, shared.chat_id, chat.title or "")

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE, tenant_id: int) -> None:
        user = update.effective_user
        lang = await self.tenants.lang_of(user.id, user.language_code)
        vip = (await self.repo.chats_of(tenant_id)).get("vip")
        twitch = await self._twitch_account(tenant_id)
        if not self.enabled or vip is None or twitch is None or not (await self.repo.access(tenant_id)).active:
            await update.message.reply_text(t(lang, "vp_closed"))
            return
        member = await self.repo.vip_member(tenant_id, user.id)
        if member and member.status == "active" and member.access_token:
            await self._grant(context.bot, tenant_id, user.id, lang, recheck=True)
            return
        try:
            device = await self.clients.twitch.start_device()
        except (PlatformError, OSError) as e:
            logger.warning(f"VIP device start failed: {e}")
            await update.message.reply_text(t(lang, "pf_unavailable"))
            return
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton(t(lang, "btn_vp_twitch_login"), url=device["verification_uri"])]]
        )
        await update.message.reply_text(
            t(
                lang,
                "vp_login",
                chat=escape(vip.title),
                login=escape(twitch.handle),
                code=escape(device.get("user_code", "")),
                minutes=int(device.get("expires_in", 1800)) // 60,
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        key = (tenant_id, user.id)
        if key in self.waiting:
            self.waiting.pop(key).cancel()
        task = asyncio.create_task(self._wait_login(context.bot, tenant_id, user.id, lang, device))
        self.waiting[key] = task
        task.add_done_callback(lambda done: self.waiting.pop(key, None) if self.waiting.get(key) is done else None)

    async def _wait_login(self, bot: Bot, tenant_id: int, user_id: int, lang: str, device: dict) -> None:
        deadline = time.time() + int(device.get("expires_in", 1800))
        interval = max(POLL_MIN, float(device.get("interval", 5)))
        while time.time() < deadline:
            await asyncio.sleep(interval)
            try:
                token = await self.clients.twitch.poll_device(device["device_code"])
            except (PlatformError, OSError) as e:
                logger.info(f"VIP login stopped for {user_id}: {e}")
                with contextlib.suppress(TelegramError):
                    await bot.send_message(user_id, t(lang, "vp_login_failed"))
                return
            if token is None:
                continue
            await self._save_token(tenant_id, user_id, token)
            await self._grant(bot, tenant_id, user_id, lang)
            return
        with contextlib.suppress(TelegramError):
            await bot.send_message(user_id, t(lang, "vp_login_expired"))

    async def _save_token(self, tenant_id: int, user_id: int, token: dict) -> None:
        access = token["access_token"]
        me = await self.clients.twitch.me(access)
        await self.repo.save_vip(
            tenant_id,
            user_id,
            twitch_id=me["id"],
            twitch_login=me.get("login", ""),
            access_token=self.vault.seal(access),
            refresh_token=self.vault.seal(token.get("refresh_token", "")),
            expires_at=time.time() + int(token.get("expires_in", 3600)),
            status="pending",
            failures=0,
        )

    async def _token(self, member) -> str:
        if member.expires_at - time.time() > 300:
            return self.vault.open(member.access_token)
        token = await self.clients.twitch.refresh(self.vault.open(member.refresh_token))
        await self.repo.save_vip(
            member.tenant_id,
            member.user_id,
            access_token=self.vault.seal(token["access_token"]),
            refresh_token=self.vault.seal(token.get("refresh_token") or self.vault.open(member.refresh_token)),
            expires_at=time.time() + int(token.get("expires_in", 3600)),
        )
        return token["access_token"]

    async def _subscribed(self, member) -> bool:
        twitch = await self._twitch_account(member.tenant_id)
        if twitch is None:
            return False
        return await self.clients.twitch.is_subscribed(await self._token(member), twitch.external_id, member.twitch_id)

    async def _grant(self, bot: Bot, tenant_id: int, user_id: int, lang: str, recheck: bool = False) -> None:
        member = await self.repo.vip_member(tenant_id, user_id)
        vip = (await self.repo.chats_of(tenant_id)).get("vip")
        if member is None or vip is None:
            return
        try:
            subscribed = await self._subscribed(member)
        except (PlatformError, OSError) as e:
            logger.warning(f"VIP check failed for {user_id}: {e}")
            with contextlib.suppress(TelegramError):
                await bot.send_message(user_id, t(lang, "pf_unavailable"))
            return
        twitch = await self._twitch_account(tenant_id)
        if not subscribed:
            await self.repo.save_vip(tenant_id, user_id, status="denied", checked_at=time.time())
            with contextlib.suppress(TelegramError):
                await bot.send_message(
                    user_id, t(lang, "vp_not_sub", login=escape(twitch.handle)), parse_mode=ParseMode.HTML
                )
            return
        await self.repo.save_vip(tenant_id, user_id, status="active", checked_at=time.time(), failures=0)
        try:
            invite = await bot.create_chat_invite_link(
                vip.chat_id, expire_date=int(time.time()) + VIP_INVITE_SECONDS, member_limit=1, name=f"vip {user_id}"
            )
        except TelegramError as e:
            logger.warning(f"VIP invite failed in {vip.chat_id}: {e}")
            with contextlib.suppress(TelegramError):
                await bot.send_message(user_id, t(lang, "pf_unavailable"))
            return
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "btn_vp_join"), url=invite.invite_link)]])
        with contextlib.suppress(TelegramError):
            await bot.send_message(
                user_id,
                t(lang, "vp_granted", chat=escape(vip.title), minutes=VIP_INVITE_SECONDS // 60),
                parse_mode=ParseMode.HTML,
                reply_markup=keyboard,
            )
        logger.info(f"VIP GRANTED | tenant={tenant_id} | user_id={user_id} | twitch={member.twitch_login}")

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        change = update.chat_member
        chat = await self.repo.chat(change.chat.id)
        if not chat or chat.kind != "vip":
            return
        if in_chat(change.old_chat_member) or not in_chat(change.new_chat_member):
            return
        user = change.new_chat_member.user
        if user.is_bot or change.new_chat_member.status in (ChatMember.ADMINISTRATOR, ChatMember.OWNER):
            return
        if user.id == await self.repo.owner_of(chat.tenant_id):
            return
        member = await self.repo.vip_member(chat.tenant_id, user.id)
        if member and member.status == "active":
            return
        await self._remove(context.bot, chat.chat_id, user.id)
        logger.info(f"VIP REJECTED | tenant={chat.tenant_id} | user_id={user.id}")

    @staticmethod
    async def _remove(bot: Bot, chat_id: int, user_id: int) -> None:
        with contextlib.suppress(TelegramError):
            await bot.ban_chat_member(chat_id, user_id, until_date=int(time.time()) + 60)
            await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)

    async def recheck(self, bot: Bot) -> int:
        removed = 0
        now = time.time()
        for member in await self.repo.vip_members(status="active"):
            if now - member.checked_at < VIP_CHECK_SECONDS:
                continue
            vip = (await self.repo.chats_of(member.tenant_id)).get("vip")
            if vip is None:
                continue
            lang = await self.tenants.lang_of(member.user_id)
            try:
                subscribed = await self._subscribed(member)
            except (PlatformError, OSError) as e:
                failures = member.failures + 1
                logger.warning(f"VIP recheck failed for {member.user_id}: {e}")
                if failures < MAX_FAILURES:
                    await self.repo.save_vip(member.tenant_id, member.user_id, failures=failures, checked_at=now)
                    continue
                subscribed = False
            if subscribed:
                await self.repo.save_vip(member.tenant_id, member.user_id, checked_at=now, failures=0)
                continue
            await self.repo.save_vip(member.tenant_id, member.user_id, status="removed", checked_at=now)
            await self._remove(bot, vip.chat_id, member.user_id)
            removed += 1
            with contextlib.suppress(TelegramError):
                await bot.send_message(
                    member.user_id, t(lang, "vp_expired", chat=escape(vip.title)), parse_mode=ParseMode.HTML
                )
            logger.info(f"VIP REMOVED | tenant={member.tenant_id} | user_id={member.user_id}")
        return removed

    async def loop(self, bot: Bot) -> None:
        while True:
            try:
                await self.recheck(bot)
            except Exception:
                logger.exception("VIP recheck failed")
            await asyncio.sleep(600)

    async def stop(self) -> None:
        tasks = list(self.waiting.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
