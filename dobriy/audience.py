import asyncio
import contextlib
import logging
import time
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

from dobriy.config import (
    BROADCAST_BATCH,
    BROADCAST_CHECK_SECONDS,
    FUNNEL_BATCH,
    FUNNEL_CHECK_SECONDS,
    FUNNEL_DELAYS,
    FUNNEL_STEPS_MAX,
)
from dobriy.i18n import t
from dobriy.join_requests import subscribe_url
from dobriy.posts import parse_when, when
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, fmt, parse_button, percent

logger = logging.getLogger("dobriy")

SEGMENTS = ("all", "7", "30")
BROADCAST_PRESETS = {"1h": 3600, "3h": 3 * 3600}


def delay_text(lang: str, seconds: int) -> str:
    if seconds == 0:
        return t(lang, "fn_d_now")
    if seconds < 86400:
        return t(lang, "fn_d_hours", n=seconds // 3600)
    return t(lang, "fn_d_days", n=seconds // 86400)


def markup(item) -> InlineKeyboardMarkup | None:
    if item.button_text and item.button_url:
        return InlineKeyboardMarkup([[InlineKeyboardButton(item.button_text, url=item.button_url)]])
    return None


class Audience:
    LEVEL = 2
    ACTIONS = (
        "fnnew",
        "fsdel",
        "fsdly",
        "fsbtn",
        "fsbdel",
        "fsprev",
        "bcnew",
        "bcaud",
        "bcbtn",
        "bcbdel",
        "bcprev",
        "bcnow",
        "bcat",
        "bcdate",
        "bccan",
        "bcdel",
        "bcstop",
    )
    SCREENS = ("au", "fn", "fs", "bc", "be", "bt")
    FIELDS = ("fn_step", "fs_button", "bc_new", "bc_button", "bc_date")

    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants

    async def subscribe(self, update: Update, context: ContextTypes.DEFAULT_TYPE, payload: str) -> None:
        user = update.effective_user
        tenant_part, _, link_part = payload.partition("_")
        tenant_id = int(tenant_part)
        lang = await self.tenants.lang_of(user.id, user.language_code)
        if await self.repo.owner_of(tenant_id) is None or not await self.repo.running(tenant_id):
            await update.message.reply_text(t(lang, "au_closed"))
            return
        link_id = int(link_part) if link_part.isdigit() else await self.repo.user_link(tenant_id, user.id)
        if link_id is not None:
            link = await self.repo.invite_link(link_id)
            link_id = link.id if link and link.tenant_id == tenant_id else None
        await self.repo.subscribe(tenant_id, user.id, user.full_name or "", link_id)
        audience_lang = await self.repo.setting(tenant_id, "lang")
        chats = await self.repo.chats_of(tenant_id)
        ref = chats.get("channel") or chats.get("group")
        title = escape(ref.title) if ref else "Dobriy Manager"
        await update.message.reply_text(t(audience_lang, "au_hello", title=title), parse_mode=ParseMode.HTML)
        first = next((step for step in await self.repo.steps_of(tenant_id) if step.delay == 0), None)
        if first is not None and (await self.repo.subscriber(tenant_id, user.id)).last_delay < 0:
            if await self._deliver(context.bot, tenant_id, user.id, first):
                await self.repo.incr(tenant_id, "funnel_sent")
            await self.repo.set_subscriber(tenant_id, user.id, last_delay=0)

    async def stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        lang = await self.tenants.lang_of(user.id, user.language_code)
        count = await self.repo.unsubscribe_everywhere(user.id)
        await update.message.reply_text(t(lang, "au_stopped" if count else "au_not_subscribed"))

    async def _deliver(self, bot: Bot, tenant_id: int, user_id: int, item) -> bool:
        try:
            await bot.copy_message(user_id, item.source_chat_id, item.source_message_id, reply_markup=markup(item))
            return True
        except Forbidden:
            await self.repo.set_subscriber(tenant_id, user_id, status="blocked")
        except TelegramError as e:
            logger.info(f"Message to subscriber {user_id} of tenant {tenant_id} failed: {e}")
        return False

    async def run_funnels(self, bot: Bot, now: float | None = None) -> int:
        now = now or time.time()
        sent = 0
        for tenant_id in await self.repo.funnel_tenants():
            if not await self.repo.running(tenant_id) or not (await self.repo.access(tenant_id)).active:
                continue
            for step in await self.repo.steps_of(tenant_id):
                for user_id in await self.repo.due_for_step(step, now, FUNNEL_BATCH):
                    if await self._deliver(bot, tenant_id, user_id, step):
                        sent += 1
                        await self.repo.incr(tenant_id, "funnel_sent")
                    await self.repo.set_subscriber(tenant_id, user_id, last_delay=step.delay)
        return sent

    async def run_broadcasts(self, bot: Bot, now: float | None = None) -> int:
        now = now or time.time()
        handled = 0
        for item in await self.repo.runnable_broadcasts(now):
            if item.status == "scheduled":
                total = await self.repo.audience_count(item.tenant_id, item.audience)
                await self.repo.update_broadcast(item.id, status="sending", total=total)
                item = await self.repo.broadcast(item.id)
            if not (await self.repo.access(item.tenant_id)).active:
                await self._finish(bot, item.id, "canceled")
                continue
            batch = await self.repo.audience_batch(item.tenant_id, item.audience, item.cursor, BROADCAST_BATCH)
            if not batch:
                await self._finish(bot, item.id, "done")
                continue
            for user_id in batch:
                current = await self.repo.broadcast(item.id)
                if current.status != "sending":
                    break
                delivered = await self._deliver(bot, item.tenant_id, user_id, item)
                if delivered:
                    await self.repo.incr(item.tenant_id, "broadcast_sent")
                await self.repo.update_broadcast(
                    item.id,
                    cursor=user_id,
                    sent=current.sent + int(delivered),
                    failed=current.failed + int(not delivered),
                )
            handled += 1
        return handled

    async def _finish(self, bot: Bot, broadcast_id: int, status: str) -> None:
        await self.repo.update_broadcast(broadcast_id, status=status, finished_at=time.time())
        item = await self.repo.broadcast(broadcast_id)
        lang = await self.tenants.lang_of(item.created_by)
        key = "bc_done_notice" if status == "done" else "bc_canceled_notice"
        with contextlib.suppress(TelegramError):
            await bot.send_message(
                item.created_by, t(lang, key, id=item.id, sent=fmt(item.sent), failed=fmt(item.failed))
            )
        logger.info(f"BROADCAST {status.upper()} | tenant={item.tenant_id} | id={item.id} | sent={item.sent}")

    async def loop(self, bot: Bot) -> None:
        last_funnel = 0.0
        while True:
            try:
                await self.run_broadcasts(bot)
                if time.time() - last_funnel >= FUNNEL_CHECK_SECONDS:
                    last_funnel = time.time()
                    await self.run_funnels(bot)
            except Exception:
                logger.exception("Audience loop failed")
            await asyncio.sleep(BROADCAST_CHECK_SECONDS)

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
        message = update.message
        text = (message.text or "").strip()
        if field in ("fn_step", "bc_new"):
            if message.successful_payment or text.startswith("/"):
                return True
            if field == "fn_step":
                steps = await self.repo.steps_of(tenant_id)
                used = {step.delay for step in steps}
                delay = next((d for d in FUNNEL_DELAYS if d not in used), FUNNEL_DELAYS[-1])
                item_id = await self.repo.add_step(
                    tenant_id=tenant_id,
                    delay=delay,
                    source_chat_id=message.chat_id,
                    source_message_id=message.message_id,
                )
                screen = f"fs:{item_id}"
            else:
                item_id = await self.repo.add_broadcast(
                    tenant_id=tenant_id,
                    source_chat_id=message.chat_id,
                    source_message_id=message.message_id,
                    created_by=user_id,
                )
                screen = f"be:{item_id}"
            notice = t(lang, "saved")
        elif field in ("fs_button", "bc_button"):
            parsed = parse_button(text)
            if parsed is None:
                await message.reply_text(t(lang, "bad_button"))
                return True
            if field == "fs_button":
                await self.repo.update_step(pending["item"], button_text=parsed["text"], button_url=parsed["url"])
                screen = f"fs:{pending['item']}"
            else:
                await self.repo.update_broadcast(pending["item"], button_text=parsed["text"], button_url=parsed["url"])
                screen = f"be:{pending['item']}"
            notice = t(lang, "saved")
        else:
            moment = parse_when(text)
            if moment is None:
                await message.reply_text(t(lang, "po_bad_date"))
                return True
            await self.repo.update_broadcast(pending["item"], status="scheduled", send_at=moment)
            screen, notice = f"be:{pending['item']}", t(lang, "po_scheduled_done", date=when(moment))
        context.user_data.pop("await", None)
        body, keyboard = await self.render(context.bot, tenant_id, lang, screen)
        await message.reply_text(
            f"{notice}\n\n{body}", parse_mode=ParseMode.HTML, reply_markup=keyboard, disable_web_page_preview=True
        )
        return True

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        head, _, extra = arg.partition(":")
        if name == "fnnew":
            if len(await self.repo.steps_of(tenant_id)) >= FUNNEL_STEPS_MAX:
                return t(lang, "fn_full", max=FUNNEL_STEPS_MAX), "fn"
            context.user_data["await"] = {"tenant": tenant_id, "field": "fn_step"}
            return "", "ask:fn_step"
        if name == "bcnew":
            context.user_data["await"] = {"tenant": tenant_id, "field": "bc_new"}
            return "", "ask:bc_new"
        if name.startswith("fs"):
            step = await self.repo.step(int(head)) if head.isdigit() else None
            if step is None or step.tenant_id != tenant_id:
                return "", "fn"
            return await self._apply_step(context, user_id, tenant_id, lang, name, step)
        item = await self.repo.broadcast(int(head)) if head.isdigit() else None
        if item is None or item.tenant_id != tenant_id:
            return "", "bc"
        return await self._apply_broadcast(context, user_id, tenant_id, lang, name, item, extra)

    async def _apply_step(self, context, user_id: int, tenant_id: int, lang: str, name: str, step) -> tuple[str, str]:
        if name == "fsdel":
            await self.repo.delete_step(step.id)
            return t(lang, "fn_deleted"), "fn"
        if name == "fsdly":
            following = FUNNEL_DELAYS[(FUNNEL_DELAYS.index(step.delay) + 1) % len(FUNNEL_DELAYS)]
            await self.repo.update_step(step.id, delay=following, created_at=time.time())
        elif name == "fsbtn":
            context.user_data["await"] = {"tenant": tenant_id, "field": "fs_button", "item": step.id}
            return "", "ask:fs_button"
        elif name == "fsbdel":
            await self.repo.update_step(step.id, button_text=None, button_url=None)
        elif name == "fsprev":
            with contextlib.suppress(TelegramError):
                await context.bot.copy_message(
                    user_id, step.source_chat_id, step.source_message_id, reply_markup=markup(step)
                )
            return t(lang, "po_preview_sent"), f"fs:{step.id}"
        return "", f"fs:{step.id}"

    async def _apply_broadcast(
        self, context, user_id: int, tenant_id: int, lang: str, name: str, item, extra: str
    ) -> tuple[str, str]:
        back = f"be:{item.id}"
        editable = item.status in ("draft", "scheduled")
        if name == "bcdel" and item.status != "sending":
            await self.repo.delete_broadcast(item.id)
            return t(lang, "po_deleted"), "bc"
        if name == "bcstop" and item.status == "sending":
            await self.repo.update_broadcast(item.id, status="canceled", finished_at=time.time())
            return t(lang, "bc_stopped"), back
        if name == "bcprev":
            with contextlib.suppress(TelegramError):
                await context.bot.copy_message(
                    user_id, item.source_chat_id, item.source_message_id, reply_markup=markup(item)
                )
            return t(lang, "po_preview_sent"), back
        if not editable:
            return "", back
        if name == "bcaud":
            segments = list(SEGMENTS) + [f"l{link.id}" for link in await self.repo.invite_links(tenant_id, "track")]
            current = segments.index(item.audience) if item.audience in segments else -1
            await self.repo.update_broadcast(item.id, audience=segments[(current + 1) % len(segments)])
        elif name == "bcbtn":
            context.user_data["await"] = {"tenant": tenant_id, "field": "bc_button", "item": item.id}
            return "", "ask:bc_button"
        elif name == "bcbdel":
            await self.repo.update_broadcast(item.id, button_text=None, button_url=None)
        elif name == "bcnow":
            if not (await self.repo.access(tenant_id)).active:
                return t(lang, "po_access"), back
            total = await self.repo.audience_count(tenant_id, item.audience)
            if not total:
                return t(lang, "bc_empty"), back
            await self.repo.update_broadcast(item.id, status="sending", total=total, send_at=time.time())
            return t(lang, "bc_started", n=fmt(total)), back
        elif name == "bcat" and extra in BROADCAST_PRESETS:
            moment = time.time() + BROADCAST_PRESETS[extra]
            await self.repo.update_broadcast(item.id, status="scheduled", send_at=moment)
            return t(lang, "po_scheduled_done", date=when(moment)), back
        elif name == "bcdate":
            context.user_data["await"] = {"tenant": tenant_id, "field": "bc_date", "item": item.id}
            return "", "ask:bc_date"
        elif name == "bccan":
            await self.repo.update_broadcast(item.id, status="draft", send_at=None)
        return "", back

    async def _segment_name(self, lang: str, segment: str) -> str:
        if segment.startswith("l") and segment[1:].isdigit():
            link = await self.repo.invite_link(int(segment[1:]))
            return t(lang, "bc_seg_link", name=escape(link.name) if link else "?")
        return t(lang, f"bc_seg_{segment}")

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        kind, _, arg = screen.partition(":")
        if kind == "fn":
            return await self._funnel(tenant_id, lang)
        if kind == "fs" and arg.isdigit():
            return await self._step_screen(tenant_id, lang, int(arg))
        if kind == "bc":
            return await self._broadcasts(tenant_id, lang)
        if kind == "be" and arg.isdigit():
            return await self._broadcast_screen(tenant_id, lang, int(arg))
        if kind == "bt" and arg.isdigit():
            return self._time_screen(tenant_id, lang, int(arg))
        return await self._overview(bot, tenant_id, lang)

    async def _overview(self, bot: Bot, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        totals = await self.repo.audience_totals(tenant_id)
        week = await self.repo.audience_count(tenant_id, "7")
        lead = await self.repo.enabled(tenant_id, "lead_button")
        lines = [
            f"<b>{t(lang, 'au_title')}</b>",
            "",
            t(lang, "au_intro"),
            "",
            t(lang, "au_active", n=fmt(totals["active"]), week=fmt(week)),
            t(lang, "au_gone", stopped=fmt(totals["stopped"]), blocked=fmt(totals["blocked"])),
            "",
            t(lang, "au_link"),
            f"<code>{subscribe_url(bot, tenant_id)}</code>",
        ]
        rows = [
            [button(t(lang, "btn_invite_links"), p + "lk")],
            [button(t(lang, "btn_funnel"), p + "fn"), button(t(lang, "btn_broadcasts"), p + "bc")],
            [button(f"{t(lang, 'tg_lead_button')}: {t(lang, 'on' if lead else 'off')}", p + "tg:lead_button:au")],
            [button(t(lang, "btn_back"), p + "m")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _funnel(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        steps = await self.repo.steps_of(tenant_id)
        lines = [f"<b>{t(lang, 'fn_title')}</b>", "", t(lang, "fn_intro"), ""]
        rows = []
        for number, step in enumerate(steps, 1):
            label = t(lang, "fn_line", n=number, delay=delay_text(lang, step.delay))
            lines.append(label)
            rows.append([button(label, f"{p}fs:{step.id}")])
        if not steps:
            lines.append(t(lang, "fn_none"))
        if not await self.repo.enabled(tenant_id, "lead_button"):
            lines += ["", t(lang, "fn_lead_off")]
        if len(steps) < FUNNEL_STEPS_MAX:
            rows.append([button(t(lang, "btn_fn_new"), p + "fnnew")])
        rows.append([button(t(lang, "btn_back"), p + "au")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _step_screen(self, tenant_id: int, lang: str, step_id: int) -> Screen:
        p = f"t{tenant_id}:"
        step = await self.repo.step(step_id)
        if step is None or step.tenant_id != tenant_id:
            return t(lang, "fn_deleted"), InlineKeyboardMarkup([[button(t(lang, "btn_back"), p + "fn")]])
        lines = [
            f"<b>{t(lang, 'fn_step_title')}</b>",
            "",
            t(lang, "fn_when", delay=delay_text(lang, step.delay)),
            t(lang, "po_button", button=escape(step.button_text or t(lang, "po_no_button"))),
        ]
        rows = [
            [button(t(lang, "btn_fn_delay", delay=delay_text(lang, step.delay)), f"{p}fsdly:{step.id}")],
            [
                button(t(lang, "btn_po_button_del"), f"{p}fsbdel:{step.id}")
                if step.button_url
                else button(t(lang, "btn_po_button_add"), f"{p}fsbtn:{step.id}")
            ],
            [button(t(lang, "btn_po_preview"), f"{p}fsprev:{step.id}")],
            [button(t(lang, "btn_po_delete"), f"{p}fsdel:{step.id}"), button(t(lang, "btn_back"), p + "fn")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _status(self, lang: str, item) -> str:
        if item.status == "scheduled":
            return t(lang, "po_status_scheduled", date=when(item.send_at))
        if item.status == "sending":
            return t(lang, "bc_status_sending", sent=fmt(item.sent), total=fmt(item.total))
        if item.status == "done":
            return t(lang, "bc_status_done", sent=fmt(item.sent), failed=fmt(item.failed))
        if item.status == "canceled":
            return t(lang, "bc_status_canceled", sent=fmt(item.sent))
        return t(lang, "po_status_draft")

    async def _broadcasts(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        items = await self.repo.broadcasts_of(tenant_id)
        lines = [f"<b>{t(lang, 'bc_title')}</b>", "", t(lang, "bc_intro"), ""]
        rows = []
        for item in items:
            label = t(lang, "bc_line", id=item.id, status=self._status(lang, item))
            lines.append(label)
            rows.append([button(label[:60], f"{p}be:{item.id}")])
        if not items:
            lines.append(t(lang, "bc_none"))
        rows.append([button(t(lang, "btn_bc_new"), p + "bcnew")])
        rows.append([button(t(lang, "btn_back"), p + "au")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _broadcast_screen(self, tenant_id: int, lang: str, broadcast_id: int) -> Screen:
        p = f"t{tenant_id}:"
        item = await self.repo.broadcast(broadcast_id)
        if item is None or item.tenant_id != tenant_id:
            return t(lang, "po_deleted"), InlineKeyboardMarkup([[button(t(lang, "btn_back"), p + "bc")]])
        count = await self.repo.audience_count(tenant_id, item.audience)
        lines = [
            t(lang, "bc_editor_title", id=item.id),
            "",
            t(lang, "bc_audience", segment=await self._segment_name(lang, item.audience), n=fmt(count)),
            t(lang, "po_button", button=escape(item.button_text or t(lang, "po_no_button"))),
            t(lang, "po_state", status=self._status(lang, item)),
        ]
        if item.status in ("sending", "done", "canceled") and item.total:
            lines.append(t(lang, "bc_delivered", share=percent(item.sent, item.total)))
        rows = []
        if item.status in ("draft", "scheduled"):
            rows.append([button(t(lang, "btn_bc_audience"), f"{p}bcaud:{item.id}")])
            rows.append(
                [
                    button(t(lang, "btn_po_button_del"), f"{p}bcbdel:{item.id}")
                    if item.button_url
                    else button(t(lang, "btn_po_button_add"), f"{p}bcbtn:{item.id}")
                ]
            )
        rows.append([button(t(lang, "btn_po_preview"), f"{p}bcprev:{item.id}")])
        if item.status in ("draft", "scheduled"):
            rows.append([button(t(lang, "btn_bc_now", n=fmt(count)), f"{p}bcnow:{item.id}")])
            if item.status == "scheduled":
                rows.append([button(t(lang, "btn_po_unschedule"), f"{p}bccan:{item.id}")])
            else:
                rows.append([button(t(lang, "btn_po_schedule"), f"{p}bt:{item.id}")])
        if item.status == "sending":
            rows.append([button(t(lang, "btn_bc_stop"), f"{p}bcstop:{item.id}")])
            rows.append([button(t(lang, "btn_refresh"), f"{p}be:{item.id}")])
        bottom = [button(t(lang, "btn_back"), p + "bc")]
        if item.status != "sending":
            bottom.insert(0, button(t(lang, "btn_po_delete"), f"{p}bcdel:{item.id}"))
        rows.append(bottom)
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _time_screen(self, tenant_id: int, lang: str, broadcast_id: int) -> Screen:
        p = f"t{tenant_id}:"
        rows = [
            [
                button(t(lang, "btn_pt_1h"), f"{p}bcat:{broadcast_id}:1h"),
                button(t(lang, "btn_pt_3h"), f"{p}bcat:{broadcast_id}:3h"),
            ],
            [button(t(lang, "btn_pt_custom"), f"{p}bcdate:{broadcast_id}")],
            [button(t(lang, "btn_back"), f"{p}be:{broadcast_id}")],
        ]
        return t(lang, "bc_time_title", id=broadcast_id), InlineKeyboardMarkup(rows)
