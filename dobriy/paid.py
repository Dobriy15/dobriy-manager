import contextlib
import logging
import time
from html import escape

from telegram import (
    Bot,
    ChatAdministratorRights,
    ChatMember,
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

from dobriy.config import LINK_NAME_MAX, PAID_PERIOD, PAID_PRICE_MAX
from dobriy.i18n import t
from dobriy.links import link_id_of
from dobriy.repo import Repo
from dobriy.tenants import ACTIVE, Tenants
from dobriy.ui import Screen, button, fmt

logger = logging.getLogger("dobriy")

REQUEST_PAID = 73
PENDING_SECONDS = 600
BOT_RIGHTS = ChatAdministratorRights(
    is_anonymous=False,
    can_manage_chat=True,
    can_delete_messages=False,
    can_manage_video_chats=False,
    can_restrict_members=False,
    can_promote_members=False,
    can_change_info=False,
    can_invite_users=True,
    can_post_stories=False,
    can_edit_stories=False,
    can_delete_stories=False,
)


def parse_price(text: str) -> tuple[int, str] | None:
    price, _, name = text.partition("|")
    price = price.strip().replace(" ", "")
    name = " ".join(name.split())
    if not price.isdigit() or not 1 <= int(price) <= PAID_PRICE_MAX or len(name) > LINK_NAME_MAX:
        return None
    return int(price), name


class Paid:
    LEVEL = 3
    ACTIONS = ("pdsel", "pddel", "pdnew", "pdrev")
    SCREENS = ("pd",)
    FIELDS = ("paid_price",)

    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants

    def pending_tenant(self, user_data: dict) -> int | None:
        pending = user_data.get("paid_pending")
        if pending and time.time() - pending["at"] < PENDING_SECONDS:
            return pending["tenant"]
        return None

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        pending = context.user_data.get("await")
        if not pending or pending.get("field") not in self.FIELDS:
            return False
        user_id = update.effective_user.id
        tenant_id = pending["tenant"]
        if await self.tenants.level(user_id, tenant_id) < self.LEVEL:
            context.user_data.pop("await", None)
            return True
        lang = await self.tenants.lang_of(user_id)
        parsed = parse_price((update.message.text or "").strip())
        if parsed is None:
            await update.message.reply_text(t(lang, "pd_bad_price", max=fmt(PAID_PRICE_MAX)))
            return True
        notice = await self.create(context.bot, tenant_id, lang, *parsed)
        context.user_data.pop("await", None)
        body, keyboard = await self.render(context.bot, tenant_id, lang, "pd")
        await update.message.reply_text(
            f"{notice}\n\n{body}", parse_mode=ParseMode.HTML, reply_markup=keyboard, disable_web_page_preview=True
        )
        return True

    async def create(self, bot: Bot, tenant_id: int, lang: str, price: int, name: str) -> str:
        chat = (await self.repo.chats_of(tenant_id)).get("paid")
        if chat is None:
            return t(lang, "pd_no_chat")
        name = name or t(lang, "pd_link_name", price=price)
        try:
            invite = await bot.create_chat_subscription_invite_link(
                chat.chat_id, subscription_period=PAID_PERIOD, subscription_price=price, name=name[:LINK_NAME_MAX]
            )
        except TelegramError as e:
            logger.warning(f"Could not create subscription link for tenant {tenant_id}: {e}")
            return t(lang, "pd_failed", error=str(e))
        await self.repo.add_invite_link(
            tenant_id=tenant_id, chat_id=chat.chat_id, kind="paid", link=invite.invite_link, name=name, price=price
        )
        logger.info(f"PAID LINK | tenant={tenant_id} | price={price}")
        return t(lang, "pd_created")

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        if name == "pdsel":
            context.user_data["paid_pending"] = {"tenant": tenant_id, "at": time.time()}
            rights = BOT_RIGHTS
            keyboard = ReplyKeyboardMarkup(
                [
                    [
                        KeyboardButton(
                            t(lang, "btn_pd_pick"),
                            request_chat=KeyboardButtonRequestChat(
                                REQUEST_PAID,
                                chat_is_channel=True,
                                bot_administrator_rights=rights,
                                user_administrator_rights=rights,
                            ),
                        )
                    ]
                ],
                resize_keyboard=True,
                one_time_keyboard=True,
            )
            await context.bot.send_message(user_id, t(lang, "pd_pick"), reply_markup=keyboard)
            return "", "pd"
        if name == "pddel":
            chat = (await self.repo.chats_of(tenant_id)).get("paid")
            if chat:
                await self.repo.detach_chat(chat.chat_id)
            return t(lang, "pd_removed"), "pd"
        if name == "pdnew":
            if "paid" not in await self.repo.chats_of(tenant_id):
                return t(lang, "pd_no_chat"), "pd"
            context.user_data["await"] = {"tenant": tenant_id, "field": "paid_price"}
            return "", "ask:paid_price"
        if name == "pdrev" and arg.isdigit():
            link = await self.repo.invite_link(int(arg))
            if link and link.tenant_id == tenant_id and link.kind == "paid":
                try:
                    await context.bot.revoke_chat_invite_link(link.chat_id, link.link)
                except TelegramError as e:
                    logger.info(f"Could not revoke paid link {link.id}: {e}")
                await self.repo.update_invite_link(link.id, revoked=1)
                return t(lang, "lk_revoked"), "pd"
        return "", "pd"

    async def attach(self, bot: Bot, user_id: int, tenant_id: int, chat_id: int, title: str) -> None:
        await self.repo.attach_chat(tenant_id, chat_id, "paid", title)
        lang = await self.tenants.lang_of(user_id)
        logger.info(f"PAID CHAT | tenant={tenant_id} | chat={chat_id}")
        with contextlib.suppress(TelegramError):
            await bot.send_message(
                user_id,
                t(lang, "pd_connected", title=escape(title)),
                parse_mode=ParseMode.HTML,
                reply_markup=ReplyKeyboardRemove(),
            )
            text, keyboard = await self.render(bot, tenant_id, lang, "pd")
            await bot.send_message(
                user_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard, disable_web_page_preview=True
            )

    async def handle_chat_shared(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        shared = update.message.chat_shared
        user_id = update.effective_user.id
        tenant_id = self.pending_tenant(context.user_data)
        if tenant_id is None or await self.tenants.level(user_id, tenant_id) < self.LEVEL:
            return
        context.user_data.pop("paid_pending", None)
        lang = await self.tenants.lang_of(user_id)
        try:
            chat = await context.bot.get_chat(shared.chat_id)
            member = await context.bot.get_chat_member(shared.chat_id, context.bot.id)
        except TelegramError:
            member = None
        if member is None or member.status != ChatMember.ADMINISTRATOR:
            await update.message.reply_text(t(lang, "vp_not_admin"), reply_markup=ReplyKeyboardRemove())
            return
        known = await self.repo.chat(shared.chat_id)
        if known and (known.tenant_id != tenant_id or known.kind != "paid"):
            await update.message.reply_text(t(lang, "pd_taken"), reply_markup=ReplyKeyboardRemove())
            return
        await self.attach(context.bot, user_id, tenant_id, shared.chat_id, chat.title or "")

    async def handle_member_update(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        member = update.chat_member
        chat = await self.repo.chat(member.chat.id)
        if not chat or chat.kind != "paid":
            return
        user_id = member.new_chat_member.user.id
        was = member.old_chat_member.status in ACTIVE
        now = member.new_chat_member.status in ACTIVE
        if not was and now:
            link_id = await link_id_of(self.repo, chat.tenant_id, getattr(member, "invite_link", None))
            await self.repo.link_joined(chat.tenant_id, user_id, link_id)
            logger.info(f"PAID JOIN | tenant={chat.tenant_id} | user_id={user_id} | link={link_id}")
        elif was and not now:
            await self.repo.link_left(chat.tenant_id, user_id)

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        p = f"t{tenant_id}:"
        chat = (await self.repo.chats_of(tenant_id)).get("paid")
        lines = [f"<b>{t(lang, 'pd_title')}</b>", "", t(lang, "pd_intro"), ""]
        rows = []
        if chat is None:
            lines.append(t(lang, "pd_no_chat"))
            rows.append([button(t(lang, "btn_pd_select"), p + "pdsel")])
        else:
            links = await self.repo.invite_links(tenant_id, "paid")
            active = recent = income = 0
            details = []
            for link in links:
                stats = await self.repo.link_stats(link.id, 30)
                active += stats["active"]
                recent += stats["recent"]
                income += stats["recent"] * link.price
                details.append(
                    t(
                        lang,
                        "pd_line",
                        name=escape(link.name),
                        price=fmt(link.price),
                        active=fmt(stats["active"]),
                        link=escape(link.link),
                    )
                )
            lines += [
                t(lang, "pd_chat", title=escape(chat.title)),
                t(lang, "pd_active", n=fmt(active)),
                t(lang, "pd_recent", n=fmt(recent), stars=fmt(income)),
                "",
            ]
            lines += details or [t(lang, "pd_no_links")]
            lines += ["", t(lang, "pd_hint")]
            rows.append([button(t(lang, "btn_pd_new"), p + "pdnew")])
            rows += [[button(t(lang, "btn_pd_revoke", name=link.name), f"{p}pdrev:{link.id}")] for link in links[:5]]
            rows.append([button(t(lang, "btn_vp_change"), p + "pdsel"), button(t(lang, "btn_vp_off"), p + "pddel")])
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)
