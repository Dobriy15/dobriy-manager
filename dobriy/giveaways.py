import asyncio
import contextlib
import logging
import secrets
import time
from datetime import datetime
from html import escape

from telegram import Bot, ChatMember, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import TIMEZONE
from dobriy.i18n import t
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, fmt

logger = logging.getLogger("dobriy")

ENTER_PREFIX = "gwj:"
WINNER_CHOICES = (1, 3, 5)
DURATIONS = {"1h": 3600, "1d": 86400, "3d": 3 * 86400, "7d": 7 * 86400}
ACTIVE_DAYS = 30
COUNTER_REFRESH = 30
PRIZE_MAX = 300
MEMBER_STATUSES = {ChatMember.MEMBER, ChatMember.ADMINISTRATOR, ChatMember.OWNER, ChatMember.RESTRICTED}


def mention(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{escape(name)}</a>'


class Giveaways:
    ACTIONS = ("gwnew", "gwwin", "gwdur", "gwreq", "gwact", "gwpub", "gwend", "gwcan", "gwdel")
    SCREENS = ("gw", "ge")
    FIELDS = ("gw_prize",)

    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants
        self.shown: dict[int, float] = {}

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        pending = context.user_data.get("await")
        if not pending or pending.get("field") not in self.FIELDS:
            return False
        user_id = update.effective_user.id
        tenant_id = pending["tenant"]
        if not await self.tenants.can_manage(user_id, tenant_id):
            context.user_data.pop("await", None)
            return True
        lang = await self.tenants.lang_of(user_id)
        prize = (update.message.text or "").strip()
        if not prize:
            return True
        if len(prize) > PRIZE_MAX:
            await update.message.reply_text(t(lang, "too_long", length=len(prize), max=PRIZE_MAX))
            return True
        context.user_data.pop("await", None)
        chats = await self.repo.chats_of(tenant_id)
        giveaway_id = await self.repo.add_giveaway(
            tenant_id=tenant_id,
            prize=prize,
            winners=1,
            ends_at=None,
            require_member=1 if "channel" in chats else 0,
            require_active=0,
            status="draft",
            created_by=user_id,
        )
        await self.repo.set_setting(tenant_id, "gw_duration", "1d")
        body, keyboard = await self.render(context.bot, tenant_id, lang, f"ge:{giveaway_id}")
        await update.message.reply_text(
            f"{t(lang, 'saved')}\n\n{body}", parse_mode=ParseMode.HTML, reply_markup=keyboard
        )
        return True

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        if name == "gwnew":
            context.user_data["await"] = {"tenant": tenant_id, "field": "gw_prize"}
            return "", "ask:gw_prize"
        head, _, value = arg.partition(":")
        giveaway = await self.repo.giveaway(int(head)) if head.isdigit() else None
        if giveaway is None or giveaway.tenant_id != tenant_id:
            return "", "gw"
        screen = f"ge:{giveaway.id}"
        if giveaway.status == "draft":
            if name == "gwwin" and value.isdigit() and int(value) in WINNER_CHOICES:
                await self.repo.update_giveaway(giveaway.id, winners=int(value))
            elif name == "gwdur" and value in DURATIONS:
                await self.repo.set_setting(tenant_id, "gw_duration", value)
            elif name == "gwreq":
                await self.repo.update_giveaway(giveaway.id, require_member=0 if giveaway.require_member else 1)
            elif name == "gwact":
                await self.repo.update_giveaway(giveaway.id, require_active=0 if giveaway.require_active else 1)
            elif name == "gwpub":
                return await self._publish(context.bot, tenant_id, lang, giveaway), screen
            elif name == "gwdel":
                await self.repo.update_giveaway(giveaway.id, status="deleted")
                return t(lang, "po_deleted"), "gw"
        elif giveaway.status == "active":
            if name == "gwend":
                await self.finish(context.bot, giveaway.id)
                return t(lang, "gw_finished"), screen
            if name == "gwcan":
                await self.repo.update_giveaway(giveaway.id, status="canceled")
                await self._close_post(context.bot, giveaway, t(await self._audience(tenant_id), "gw_canceled_post"))
                return t(lang, "gw_canceled"), screen
        return "", screen

    async def _audience(self, tenant_id: int) -> str:
        return await self.repo.setting(tenant_id, "lang")

    def _join_markup(self, lang: str, giveaway_id: int, count: int) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton(t(lang, "btn_gw_join", n=fmt(count)), callback_data=f"{ENTER_PREFIX}{giveaway_id}")]]
        )

    async def _post_text(self, giveaway, lang: str) -> str:
        lines = [t(lang, "gw_post_title"), "", f"<b>{escape(giveaway.prize)}</b>", ""]
        lines.append(t(lang, "gw_post_winners", n=giveaway.winners))
        lines.append(
            t(lang, "gw_post_until", date=datetime.fromtimestamp(giveaway.ends_at, TIMEZONE).strftime("%d.%m %H:%M"))
        )
        conditions = []
        if giveaway.require_member:
            conditions.append(t(lang, "gw_cond_member"))
        if giveaway.require_active:
            conditions.append(t(lang, "gw_cond_active", days=ACTIVE_DAYS))
        if conditions:
            lines += ["", t(lang, "gw_post_conditions")] + [f"• {condition}" for condition in conditions]
        lines += ["", t(lang, "gw_post_hint")]
        return "\n".join(lines)

    async def _publish(self, bot: Bot, tenant_id: int, lang: str, giveaway) -> str:
        chats = await self.repo.chats_of(tenant_id)
        target = chats.get("channel") or chats.get("group")
        if target is None:
            return t(lang, "warn_no_channel")
        if not (await self.repo.access(tenant_id)).active:
            return t(lang, "po_access")
        if giveaway.require_active and "group" not in chats:
            await self.repo.update_giveaway(giveaway.id, require_active=0)
        duration = await self.repo.setting(tenant_id, "gw_duration")
        ends_at = time.time() + DURATIONS.get(duration, 86400)
        await self.repo.update_giveaway(giveaway.id, ends_at=ends_at)
        giveaway = await self.repo.giveaway(giveaway.id)
        audience = await self._audience(tenant_id)
        try:
            sent = await bot.send_message(
                target.chat_id,
                await self._post_text(giveaway, audience),
                parse_mode=ParseMode.HTML,
                reply_markup=self._join_markup(audience, giveaway.id, 0),
            )
        except TelegramError as e:
            return t(lang, "po_publish_failed", error=str(e))
        await self.repo.update_giveaway(
            giveaway.id, status="active", chat_id=target.chat_id, message_id=sent.message_id
        )
        await self.repo.incr(tenant_id, "giveaway")
        logger.info(f"GIVEAWAY | tenant={tenant_id} | id={giveaway.id} | winners={giveaway.winners}")
        return t(lang, "po_published")

    async def _eligible(self, bot: Bot, giveaway, user_id: int) -> str | None:
        chats = await self.repo.chats_of(giveaway.tenant_id)
        if giveaway.require_member and "channel" in chats:
            try:
                member = await bot.get_chat_member(chats["channel"].chat_id, user_id)
            except TelegramError:
                return "gw_need_member"
            if member.status not in MEMBER_STATUSES:
                return "gw_need_member"
        if giveaway.require_active and not await self.repo.wrote_since(giveaway.tenant_id, user_id, ACTIVE_DAYS):
            return "gw_need_active"
        return None

    async def enter(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        head = query.data.removeprefix(ENTER_PREFIX)
        giveaway = await self.repo.giveaway(int(head)) if head.isdigit() else None
        if giveaway is None:
            await query.answer()
            return
        lang = await self._audience(giveaway.tenant_id)
        if giveaway.status != "active" or (giveaway.ends_at and giveaway.ends_at <= time.time()):
            await query.answer(t(lang, "gw_closed"), show_alert=True)
            return
        user = query.from_user
        problem = await self._eligible(context.bot, giveaway, user.id)
        if problem:
            await query.answer(t(lang, problem, days=ACTIVE_DAYS), show_alert=True)
            return
        added = await self.repo.add_entry(giveaway.id, user.id, user.full_name or str(user.id))
        await query.answer(t(lang, "gw_joined" if added else "gw_already"), show_alert=not added)
        if added:
            await self.refresh_counter(context.bot, giveaway.id)

    async def refresh_counter(self, bot: Bot, giveaway_id: int, force: bool = False) -> None:
        if not force and time.time() - self.shown.get(giveaway_id, 0) < COUNTER_REFRESH:
            return
        giveaway = await self.repo.giveaway(giveaway_id)
        count = await self.repo.entry_count(giveaway_id)
        if count == giveaway.shown_count or not giveaway.message_id:
            return
        self.shown[giveaway_id] = time.time()
        lang = await self._audience(giveaway.tenant_id)
        with contextlib.suppress(TelegramError):
            await bot.edit_message_reply_markup(
                giveaway.chat_id, giveaway.message_id, reply_markup=self._join_markup(lang, giveaway_id, count)
            )
            await self.repo.update_giveaway(giveaway_id, shown_count=count)

    async def _close_post(self, bot: Bot, giveaway, footer: str) -> None:
        if not giveaway.message_id:
            return
        lang = await self._audience(giveaway.tenant_id)
        text = f"{await self._post_text(giveaway, lang)}\n\n{footer}"
        with contextlib.suppress(TelegramError):
            await bot.edit_message_text(
                text, chat_id=giveaway.chat_id, message_id=giveaway.message_id, parse_mode=ParseMode.HTML
            )

    async def finish(self, bot: Bot, giveaway_id: int) -> list:
        giveaway = await self.repo.giveaway(giveaway_id)
        if giveaway is None or giveaway.status != "active":
            return []
        await self.repo.update_giveaway(giveaway_id, status="finishing")
        entries = await self.repo.entries(giveaway_id)
        pool = list(entries)
        secrets.SystemRandom().shuffle(pool)
        winners = []
        for entry in pool:
            if len(winners) >= giveaway.winners:
                break
            if await self._eligible(bot, giveaway, entry.user_id) is None:
                winners.append(entry)
        lang = await self._audience(giveaway.tenant_id)
        names = ", ".join(mention(entry.user_id, entry.name) for entry in winners)
        result = t(lang, "gw_result", names=names, n=fmt(len(entries))) if winners else t(lang, "gw_no_winners")
        await self.repo.update_giveaway(
            giveaway_id, status="finished", result=",".join(str(entry.user_id) for entry in winners)
        )
        await self._close_post(bot, giveaway, result)
        if giveaway.message_id:
            with contextlib.suppress(TelegramError):
                await bot.send_message(
                    giveaway.chat_id, result, parse_mode=ParseMode.HTML, reply_to_message_id=giveaway.message_id
                )
        owner_lang = await self.tenants.lang_of(giveaway.created_by)
        with contextlib.suppress(TelegramError):
            await bot.send_message(
                giveaway.created_by,
                t(owner_lang, "gw_owner_result", prize=escape(giveaway.prize), names=names or "-", n=fmt(len(entries))),
                parse_mode=ParseMode.HTML,
            )
        logger.info(f"GIVEAWAY FINISHED | id={giveaway_id} | entries={len(entries)} | winners={len(winners)}")
        return winners

    async def loop(self, bot: Bot) -> None:
        while True:
            try:
                for giveaway in await self.repo.active_giveaways():
                    if giveaway.ends_at and giveaway.ends_at <= time.time():
                        await self.finish(bot, giveaway.id)
                    else:
                        await self.refresh_counter(bot, giveaway.id)
            except Exception:
                logger.exception("Giveaways loop failed")
            await asyncio.sleep(COUNTER_REFRESH)

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        kind, _, arg = screen.partition(":")
        p = f"t{tenant_id}:"
        if kind == "ge" and arg.isdigit():
            return await self._editor(tenant_id, lang, int(arg))
        items = await self.repo.giveaways_of(tenant_id, ("draft", "active", "finished", "canceled"))
        lines = [f"<b>{t(lang, 'gw_title')}</b>", "", t(lang, "gw_intro"), ""]
        rows = [[button(t(lang, "btn_gw_new"), p + "gwnew")]]
        for item in items[:6]:
            label = t(lang, f"gw_state_{item.status}", prize=item.prize[:30])
            rows.append([button(label[:60], f"{p}ge:{item.id}")])
        if not items:
            lines.append(t(lang, "gw_none"))
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _editor(self, tenant_id: int, lang: str, giveaway_id: int) -> Screen:
        p = f"t{tenant_id}:"
        giveaway = await self.repo.giveaway(giveaway_id)
        back = [button(t(lang, "btn_back"), p + "gw")]
        if giveaway is None or giveaway.tenant_id != tenant_id:
            return t(lang, "po_deleted"), InlineKeyboardMarkup([back])
        entries = await self.repo.entry_count(giveaway.id)
        chats = await self.repo.chats_of(tenant_id)
        lines = [
            f"<b>{t(lang, 'gw_title')}</b>",
            "",
            f"<b>{escape(giveaway.prize)}</b>",
            t(lang, "gw_winners", n=giveaway.winners),
            t(lang, "gw_entries", n=fmt(entries)),
            t(lang, f"gw_status_{giveaway.status}"),
        ]
        rows = []
        if giveaway.status == "draft":
            current = await self.repo.setting(tenant_id, "gw_duration")
            rows.append(
                [
                    button(f"[{n}]" if n == giveaway.winners else str(n), f"{p}gwwin:{giveaway.id}:{n}")
                    for n in WINNER_CHOICES
                ]
            )
            rows.append(
                [
                    button(
                        f"[{t(lang, 'gw_dur_' + code)}]" if code == current else t(lang, "gw_dur_" + code),
                        f"{p}gwdur:{giveaway.id}:{code}",
                    )
                    for code in DURATIONS
                ]
            )
            if "channel" in chats:
                state = t(lang, "on" if giveaway.require_member else "off")
                rows.append([button(t(lang, "btn_gw_member", state=state), f"{p}gwreq:{giveaway.id}")])
            if "group" in chats:
                state = t(lang, "on" if giveaway.require_active else "off")
                rows.append([button(t(lang, "btn_gw_active", state=state), f"{p}gwact:{giveaway.id}")])
            rows.append([button(t(lang, "btn_gw_publish"), f"{p}gwpub:{giveaway.id}")])
            rows.append([button(t(lang, "btn_po_delete"), f"{p}gwdel:{giveaway.id}")])
        elif giveaway.status == "active":
            lines.append(
                t(
                    lang,
                    "gw_post_until",
                    date=datetime.fromtimestamp(giveaway.ends_at, TIMEZONE).strftime("%d.%m %H:%M"),
                )
            )
            rows.append([button(t(lang, "btn_gw_finish"), f"{p}gwend:{giveaway.id}")])
            rows.append([button(t(lang, "btn_gw_cancel"), f"{p}gwcan:{giveaway.id}")])
        rows.append(back)
        return "\n".join(lines), InlineKeyboardMarkup(rows)
