import logging
from datetime import datetime
from html import escape

from telegram import Bot, ChatInviteLink, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import LINK_NAME_MAX, LINKS_MAX, TIMEZONE
from dobriy.i18n import t
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, fmt, percent

logger = logging.getLogger("dobriy")


def parse_link(text: str) -> tuple[str, float] | None:
    name, _, cost = text.partition("|")
    name = " ".join(name.split())
    if not name or len(name) > LINK_NAME_MAX:
        return None
    cost = cost.strip().replace(" ", "").replace(",", ".")
    if not cost:
        return name, 0.0
    try:
        value = float(cost)
    except ValueError:
        return None
    return (name, value) if value >= 0 else None


def money(value: float) -> str:
    return fmt(int(value)) if value == int(value) else f"{value:.2f}"


async def link_id_of(repo: Repo, tenant_id: int, invite: ChatInviteLink | None) -> int | None:
    if invite is None or not invite.invite_link:
        return None
    link = await repo.link_by_url(invite.invite_link)
    return link.id if link and link.tenant_id == tenant_id else None


class Links:
    LEVEL = 2
    ACTIONS = ("lknew", "lkdel", "lkcost")
    SCREENS = ("lk", "lv")
    FIELDS = ("link_new", "link_cost")

    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        pending = context.user_data.get("await")
        if not pending or pending.get("field") not in self.FIELDS:
            return False
        user_id = update.effective_user.id
        tenant_id, field = pending["tenant"], pending["field"]
        if not await self.tenants.can_manage(user_id, tenant_id):
            context.user_data.pop("await", None)
            return True
        lang = await self.tenants.lang_of(user_id)
        text = (update.message.text or "").strip()
        if field == "link_cost":
            parsed = parse_link(f"x|{text}")
            link = await self.repo.invite_link(pending["link"])
            if parsed is None or link is None or link.tenant_id != tenant_id:
                await update.message.reply_text(t(lang, "lk_bad_cost"))
                return True
            await self.repo.update_invite_link(link.id, cost=parsed[1])
            screen, notice = f"lv:{link.id}", t(lang, "saved")
        else:
            parsed = parse_link(text)
            if parsed is None:
                await update.message.reply_text(t(lang, "lk_bad", max=LINK_NAME_MAX))
                return True
            notice, screen = await self.create(context.bot, tenant_id, lang, *parsed)
            if screen is None:
                await update.message.reply_text(notice)
                return True
        context.user_data.pop("await", None)
        body, keyboard = await self.render(context.bot, tenant_id, lang, screen)
        await update.message.reply_text(
            f"{notice}\n\n{body}", parse_mode=ParseMode.HTML, reply_markup=keyboard, disable_web_page_preview=True
        )
        return True

    async def create(self, bot: Bot, tenant_id: int, lang: str, name: str, cost: float) -> tuple[str, str | None]:
        channel = (await self.repo.chats_of(tenant_id)).get("channel")
        if channel is None:
            return t(lang, "warn_no_channel"), None
        if len(await self.repo.invite_links(tenant_id, "track")) >= LINKS_MAX:
            return t(lang, "lk_full", max=LINKS_MAX), None
        try:
            invite = await bot.create_chat_invite_link(channel.chat_id, name=name, creates_join_request=True)
        except TelegramError as e:
            logger.warning(f"Could not create invite link for tenant {tenant_id}: {e}")
            return t(lang, "lk_failed"), None
        link_id = await self.repo.add_invite_link(
            tenant_id=tenant_id, chat_id=channel.chat_id, kind="track", link=invite.invite_link, name=name, cost=cost
        )
        logger.info(f"INVITE LINK | tenant={tenant_id} | link={link_id}")
        return t(lang, "lk_created"), f"lv:{link_id}"

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        if name == "lknew":
            context.user_data["await"] = {"tenant": tenant_id, "field": "link_new"}
            return "", "ask:link_new"
        link = await self.repo.invite_link(int(arg)) if arg.isdigit() else None
        if link is None or link.tenant_id != tenant_id:
            return "", "lk"
        if name == "lkcost":
            context.user_data["await"] = {"tenant": tenant_id, "field": "link_cost", "link": link.id}
            return "", "ask:link_cost"
        if name == "lkdel":
            try:
                await context.bot.revoke_chat_invite_link(link.chat_id, link.link)
            except TelegramError as e:
                logger.info(f"Could not revoke link {link.id}: {e}")
            await self.repo.update_invite_link(link.id, revoked=1)
            return t(lang, "lk_revoked"), "lk"
        return "", "lk"

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        kind, _, arg = screen.partition(":")
        if kind == "lv" and arg.isdigit():
            return await self._detail(tenant_id, lang, int(arg))
        p = f"t{tenant_id}:"
        links = await self.repo.invite_links(tenant_id, "track")
        lines = [f"<b>{t(lang, 'lk_title')}</b>", "", t(lang, "lk_intro"), ""]
        rows = []
        for link in links[:15]:
            stats = await self.repo.link_stats(link.id)
            lines.append(
                t(
                    lang,
                    "lk_line",
                    name=escape(link.name),
                    joined=fmt(stats["joined"]),
                    stayed=percent(stats["active"], stats["joined"]),
                )
            )
            rows.append([button(link.name, f"{p}lv:{link.id}")])
        if not links:
            lines.append(t(lang, "lk_none"))
        rows.append([button(t(lang, "btn_lk_new"), p + "lknew")])
        rows.append([button(t(lang, "btn_back"), p + "au")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _detail(self, tenant_id: int, lang: str, link_id: int) -> Screen:
        p = f"t{tenant_id}:"
        link = await self.repo.invite_link(link_id)
        if link is None or link.tenant_id != tenant_id:
            return t(lang, "lk_none"), InlineKeyboardMarkup([[button(t(lang, "btn_back"), p + "lk")]])
        stats = await self.repo.link_stats(link.id)
        created = datetime.fromtimestamp(link.created_at, TIMEZONE).strftime("%d.%m.%Y")
        lines = [
            f"<b>{escape(link.name)}</b>",
            f"<code>{escape(link.link)}</code>",
            t(lang, "lk_created_at", date=created),
            "",
            t(lang, "lk_requested", n=fmt(stats["requested"])),
            t(lang, "lk_joined", n=fmt(stats["joined"]), share=percent(stats["joined"], stats["requested"])),
            t(lang, "lk_left", n=fmt(stats["left"])),
            t(lang, "lk_active", n=fmt(stats["active"]), share=percent(stats["active"], stats["joined"])),
        ]
        if link.cost:
            lines.append(t(lang, "lk_cost", cost=money(link.cost)))
            if stats["joined"]:
                lines.append(t(lang, "lk_cpa", cost=money(link.cost / stats["joined"])))
            if stats["active"]:
                lines.append(t(lang, "lk_cpa_active", cost=money(link.cost / stats["active"])))
        lines += ["", t(lang, "lk_hint")]
        rows = [
            [button(t(lang, "btn_lk_cost"), f"{p}lkcost:{link.id}")],
            [button(t(lang, "btn_lk_revoke"), f"{p}lkdel:{link.id}")],
            [button(t(lang, "btn_back"), p + "lk")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)
