import asyncio
import contextlib
import logging
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import ContextTypes

from dobriy.billing import Billing, date_text, stars
from dobriy.config import OWNER_IDS, STAR_USD
from dobriy.i18n import LANGUAGE_NAMES, t
from dobriy.repo import Repo
from dobriy.tenants import Tenants

logger = logging.getLogger("dobriy")

PAGE_SIZE = 8
GIFT_DAYS = (7, 30)
Screen = tuple[str, InlineKeyboardMarkup]


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def pages(total: int) -> int:
    return max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)


class OwnerPanel:
    def __init__(self, repo: Repo, tenants: Tenants, billing: Billing):
        self.repo = repo
        self.tenants = tenants
        self.billing = billing
        self.broadcasts: set[asyncio.Task] = set()

    @staticmethod
    def allowed(user_id: int) -> bool:
        return user_id in OWNER_IDS

    async def command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        if not self.allowed(user_id):
            return
        context.user_data.pop("owner_await", None)
        text, keyboard = await self.render(await self.tenants.lang_of(user_id), "h")
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        user_id = query.from_user.id
        if not self.allowed(user_id):
            await query.answer()
            return
        lang = await self.tenants.lang_of(user_id)
        notice, screen = await self._apply(context, user_id, lang, query.data.removeprefix("o:"))
        await query.answer(notice or None, show_alert=len(notice) > 60)
        text, keyboard = await self.render(lang, screen)
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                raise

    async def _apply(self, context: ContextTypes.DEFAULT_TYPE, user_id: int, lang: str, action: str) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        if name == "g":
            tenant_id, _, days = arg.partition(":")
            if tenant_id.isdigit() and days.isdigit() and int(days) in GIFT_DAYS:
                until = await self.billing.gift(int(tenant_id), int(days), user_id)
                return t(lang, "own_gift_done", date=date_text(until)), f"c:{tenant_id}"
        if name == "rfy" and arg.isdigit():
            error = await self.billing.refund(context.bot, int(arg))
            if error:
                return t(lang, "own_refund_failed", error=error), "py:1"
            return t(lang, "own_refund_done", id=arg), "py:1"
        if name == "fradd":
            context.user_data["owner_await"] = "free"
            return "", "frask"
        if name == "frdel" and arg.isdigit():
            if await self.repo.remove_free(int(arg)):
                await self._tell(context.bot, int(arg), "free_revoked")
            return t(lang, "own_free_removed"), "fr"
        if name == "frt" and arg.isdigit():
            row = await self.repo.tenant(int(arg))
            if row is not None:
                if row.owner_id in await self.repo.free_ids():
                    await self.repo.remove_free(row.owner_id)
                    await self._tell(context.bot, row.owner_id, "free_revoked")
                    return t(lang, "own_free_removed"), f"c:{row.id}"
                await self.repo.add_free(row.owner_id, f"#{row.id}", user_id)
                await self._tell(context.bot, row.owner_id, "free_granted")
                return t(lang, "own_free_added"), f"c:{row.id}"
        if name == "bc":
            context.user_data["owner_await"] = "broadcast"
            return "", "bcask"
        if name == "bcn":
            context.user_data.pop("owner_await", None)
            context.user_data.pop("broadcast", None)
            return t(lang, "cancelled"), "h"
        if name == "bcy":
            text = context.user_data.pop("broadcast", None)
            if text:
                task = asyncio.create_task(self._broadcast(context.bot, user_id, lang, text))
                self.broadcasts.add(task)
                task.add_done_callback(self.broadcasts.discard)
                return t(lang, "own_broadcast_started"), "h"
            return "", "h"
        return "", action

    async def _tell(self, bot: Bot, user_id: int, key: str) -> None:
        lang = await self.tenants.lang_of(user_id)
        with contextlib.suppress(TelegramError):
            await bot.send_message(user_id, t(lang, key))

    async def _add_free(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        lang = await self.tenants.lang_of(user_id)
        target, _, note = (update.message.text or "").strip().partition(" ")
        target = target.strip()
        if not target.isdigit() or not 0 < int(target) < 10**13:
            await update.message.reply_text(t(lang, "own_free_bad"))
            return
        context.user_data.pop("owner_await", None)
        await self.repo.add_free(int(target), " ".join(note.split())[:64], user_id)
        await self._tell(context.bot, int(target), "free_granted")
        logger.info(f"FREE ACCESS | user_id={target} | by={user_id}")
        text, keyboard = await self.render(lang, "fr")
        await update.message.reply_text(
            f"{t(lang, 'own_free_added')}\n\n{text}", parse_mode=ParseMode.HTML, reply_markup=keyboard
        )

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        user_id = update.effective_user.id
        if not self.allowed(user_id):
            return False
        if context.user_data.get("owner_await") == "free":
            await self._add_free(update, context)
            return True
        if context.user_data.get("owner_await") != "broadcast":
            return False
        text = (update.message.text or "").strip()
        if not text:
            return True
        context.user_data.pop("owner_await", None)
        context.user_data["broadcast"] = text
        lang = await self.tenants.lang_of(user_id)
        recipients = await self._recipients()
        keyboard = InlineKeyboardMarkup(
            [[button(t(lang, "btn_send"), "o:bcy"), button(t(lang, "btn_cancel"), "o:bcn")]]
        )
        await update.message.reply_text(
            t(lang, "own_broadcast_preview", text=escape(text), n=len(recipients)),
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        return True

    async def _recipients(self) -> list[int]:
        owners = []
        for row in await self.repo.all_tenants():
            if await self.repo.chats_of(row.id) and row.owner_id not in owners:
                owners.append(row.owner_id)
        return owners

    async def _broadcast(self, bot: Bot, user_id: int, lang: str, text: str) -> None:
        sent = failed = 0
        for owner_id in await self._recipients():
            try:
                await bot.send_message(owner_id, text, disable_web_page_preview=True)
                sent += 1
            except Forbidden:
                failed += 1
            except TelegramError as e:
                failed += 1
                logger.warning(f"Broadcast not delivered to {owner_id}: {e}")
        logger.info(f"BROADCAST | sent={sent} | failed={failed}")
        with contextlib.suppress(TelegramError):
            await bot.send_message(user_id, t(lang, "own_broadcast_done", sent=sent, failed=failed))

    async def render(self, lang: str, screen: str) -> Screen:
        name, _, arg = screen.partition(":")
        if name == "cl":
            return await self._clients(lang, int(arg) if arg.isdigit() else 1)
        if name == "c" and arg.isdigit():
            return await self._client(lang, int(arg))
        if name == "py":
            return await self._payments(lang, int(arg) if arg.isdigit() else 1)
        if name == "rf" and arg.isdigit():
            return await self._refund_confirm(lang, int(arg))
        if name == "fr":
            return await self._free(lang)
        if name == "frask":
            return t(lang, "own_free_ask"), InlineKeyboardMarkup([[button(t(lang, "btn_cancel"), "o:fr")]])
        if name == "bcask":
            n = len(await self._recipients())
            return t(lang, "own_broadcast_ask", n=n), InlineKeyboardMarkup([[button(t(lang, "btn_cancel"), "o:bcn")]])
        return await self._home(lang)

    async def _free(self, lang: str) -> Screen:
        lines = [t(lang, "own_free_title"), "", t(lang, "own_free_intro"), ""]
        rows = []
        owned = {row.owner_id: row for row in await self.repo.all_tenants()}
        for item in await self.repo.free_users():
            tenant = owned.get(item.user_id)
            channel = await self.billing.channel_title(tenant.id, lang) if tenant else t(lang, "own_free_no_channel")
            note = f" · {escape(item.note)}" if item.note else ""
            lines.append(f'<a href="tg://user?id={item.user_id}">{item.user_id}</a>{note} · {escape(channel)}')
            rows.append([button(t(lang, "btn_own_free_remove", id=item.user_id), f"o:frdel:{item.user_id}")])
        if len(lines) == 4:
            lines.append(t(lang, "own_none"))
        rows.append([button(t(lang, "btn_own_free_add"), "o:fradd")])
        rows.append([button(t(lang, "btn_back"), "o:h")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _home(self, lang: str) -> Screen:
        counts = {"total": 0, "connected": 0, "trial": 0, "paid": 0, "renew": 0, "expired": 0, "free": 0}
        for row in await self.repo.all_tenants():
            counts["total"] += 1
            if not await self.repo.chats_of(row.id):
                continue
            counts["connected"] += 1
            access = await self.repo.make_access(row)
            if access.kind == "owner":
                continue
            if access.kind == "free":
                counts["free"] += 1
                continue
            if not access.active:
                counts["expired"] += 1
            elif access.kind == "trial":
                counts["trial"] += 1
            else:
                counts["paid"] += 1
                counts["renew"] += int(access.recurring)
        day, _ = await self.repo.revenue(1)
        month, month_count = await self.repo.revenue(30)
        total, _ = await self.repo.revenue()
        invited, rewarded = await self.repo.referral_totals()
        lines = [
            t(lang, "own_title"),
            "",
            t(lang, "own_clients", total=counts["total"], connected=counts["connected"]),
            t(
                lang,
                "own_access",
                trial=counts["trial"],
                paid=counts["paid"],
                renew=counts["renew"],
                expired=counts["expired"],
            ),
            "",
            t(lang, "own_revenue", d1=stars(day), d30=stars(month), all=stars(total)),
            t(lang, "own_payments_count", n=month_count),
            t(lang, "own_revenue_usd", usd=f"{total * STAR_USD:,.0f}".replace(",", " ")),
            t(lang, "own_referrals", invited=invited, paid=rewarded),
            t(lang, "own_free_count", n=counts["free"]),
        ]
        rows = [
            [button(t(lang, "btn_own_clients"), "o:cl:1"), button(t(lang, "btn_own_payments"), "o:py:1")],
            [button(t(lang, "btn_own_free"), "o:fr"), button(t(lang, "btn_own_broadcast"), "o:bc")],
            [button(t(lang, "btn_refresh"), "o:h")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _status(self, lang: str, access) -> str:
        if access.kind == "owner":
            return t(lang, "st_owner")
        if access.kind == "free":
            return t(lang, "st_free")
        if not access.active:
            return t(lang, "st_expired")
        if access.recurring:
            return t(lang, "st_auto", days=access.days_left)
        return t(lang, "st_trial" if access.kind == "trial" else "st_paid", days=access.days_left)

    async def _clients(self, lang: str, page: int) -> Screen:
        rows_all = await self.repo.all_tenants()
        page = min(max(page, 1), pages(len(rows_all)))
        chunk = rows_all[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        rows = []
        for row in chunk:
            title = await self.billing.channel_title(row.id, lang)
            status = self._status(lang, await self.repo.make_access(row))
            rows.append([button(f"#{row.id} {title[:28]} · {status}", f"o:c:{row.id}")])
        nav = []
        if page > 1:
            nav.append(button("<", f"o:cl:{page - 1}"))
        if page < pages(len(rows_all)):
            nav.append(button(">", f"o:cl:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([button(t(lang, "btn_back"), "o:h")])
        text = t(lang, "own_clients_title", page=page, pages=pages(len(rows_all)))
        if not rows_all:
            text += "\n\n" + t(lang, "own_none")
        return text, InlineKeyboardMarkup(rows)

    async def _client(self, lang: str, tenant_id: int) -> Screen:
        row = await self.repo.tenant(tenant_id)
        if row is None:
            return t(lang, "own_none"), InlineKeyboardMarkup([[button(t(lang, "btn_back"), "o:cl:1")]])
        access = await self.repo.access(tenant_id)
        chats = await self.repo.chats_of(tenant_id)
        none = t(lang, "not_connected")
        payments = [p for p in await self.repo.payments(tenant_id, limit=1000) if p.refunded_at is None]
        period = await self.repo.period(tenant_id, 30)
        owner_lang = await self.repo.user_lang(row.owner_id)
        lines = [
            t(lang, "own_client_title", id=tenant_id),
            "",
            t(lang, "own_client_owner", link=f'<a href="tg://user?id={row.owner_id}">{row.owner_id}</a>'),
            t(lang, "own_client_lang", language=LANGUAGE_NAMES.get(owner_lang, "-")),
            t(lang, "con_channel", title=escape(chats["channel"].title) if "channel" in chats else none),
            t(lang, "con_group", title=escape(chats["group"].title) if "group" in chats else none),
            t(lang, "own_client_since", date=date_text(row.created_at)),
            "",
            f"{self._status(lang, access)}"
            + ("" if access.kind in ("owner", "free") else f" · {date_text(access.until)}"),
            t(
                lang,
                "own_client_paid",
                n=sum(1 for p in payments if p.stars > 0),
                stars=stars(sum(p.stars for p in payments)),
            ),
            t(
                lang,
                "own_client_30d",
                joins=period["join"],
                approved=period["approved"],
                messages=period["grp_msg"],
            ),
        ]
        free_key = "btn_own_free_off" if access.kind == "free" else "btn_own_free_on"
        rows = [
            [button(t(lang, "btn_own_gift", days=days), f"o:g:{tenant_id}:{days}") for days in GIFT_DAYS],
            [button(t(lang, free_key), f"o:frt:{tenant_id}")],
            [button(t(lang, "btn_open_panel"), f"t{tenant_id}:m")],
            [button(t(lang, "btn_back"), "o:cl:1")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _payment_line(self, lang: str, p) -> str:
        labels = {"gift": "own_gift_label", "referral": "own_referral_label"}
        plan = t(lang, labels[p.plan]) if p.plan in labels else p.plan
        state = t(lang, "own_refunded") if p.refunded_at else ""
        return t(
            lang,
            "own_payment_line",
            id=p.id,
            date=date_text(p.created_at),
            tenant=p.tenant_id,
            plan=plan,
            stars=stars(p.stars),
            state=state,
        )

    async def _payments(self, lang: str, page: int) -> Screen:
        page = max(page, 1)
        items = await self.repo.payments(limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
        more = len(items) > PAGE_SIZE
        items = items[:PAGE_SIZE]
        lines = [t(lang, "own_payments_title", page=page), ""]
        lines += [self._payment_line(lang, p) for p in items] or [t(lang, "own_none")]
        rows = [[button(t(lang, "btn_own_refund", id=p.id), f"o:rf:{p.id}")] for p in items if p.refunded_at is None]
        nav = []
        if page > 1:
            nav.append(button("<", f"o:py:{page - 1}"))
        if more:
            nav.append(button(">", f"o:py:{page + 1}"))
        if nav:
            rows.append(nav)
        rows.append([button(t(lang, "btn_back"), "o:h")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _refund_confirm(self, lang: str, payment_id: int) -> Screen:
        p = await self.repo.payment(payment_id)
        if p is None or p.refunded_at is not None:
            return t(lang, "own_none"), InlineKeyboardMarkup([[button(t(lang, "btn_back"), "o:py:1")]])
        text = t(lang, "own_refund_confirm", id=p.id, stars=stars(p.stars), tenant=p.tenant_id, days=p.days)
        rows = [[button(t(lang, "btn_yes_refund"), f"o:rfy:{p.id}"), button(t(lang, "btn_cancel"), "o:py:1")]]
        return text, InlineKeyboardMarkup(rows)
