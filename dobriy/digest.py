import asyncio
import logging
from datetime import datetime, timedelta
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError

from dobriy.config import DIGEST_HOUR, DIGEST_WEEKDAY, local_now
from dobriy.i18n import t
from dobriy.repo import Repo
from dobriy.tenants import Tenants

logger = logging.getLogger("dobriy")

CHECK_INTERVAL = 900
MODERATION_KINDS = ("mod_link", "mod_forward", "mod_stopword", "mod_channel", "mod_flood")


def fmt(number: int) -> str:
    return f"{number:,}".replace(",", " ")


def signed(number: int) -> str:
    return ("+" if number > 0 else "") + fmt(number)


def delta(current: int, previous: int) -> str:
    if previous == 0:
        return "+0%" if current == 0 else "—"
    change = round((current - previous) * 100 / previous)
    return f"{'+' if change >= 0 else ''}{change}%"


def week_key(now: datetime) -> str:
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}"


class Digest:
    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants

    async def build(self, tenant_id: int, lang: str, now: datetime | None = None) -> str:
        now = now or local_now()
        last = now - timedelta(days=1)
        first = now - timedelta(days=7)
        days = [(first - timedelta(days=7)).strftime("%Y-%m-%d"), (last - timedelta(days=7)).strftime("%Y-%m-%d")]
        current_days = [first.strftime("%Y-%m-%d"), last.strftime("%Y-%m-%d")]
        cur = await self.repo.period_between(tenant_id, *current_days)
        prev = await self.repo.period_between(tenant_id, *days)
        active = await self.repo.active_between(tenant_id, *current_days)
        chats = await self.repo.chats_of(tenant_id)
        ref = chats.get("channel") or chats.get("group")
        title = escape(ref.title if ref else t(lang, "tenant_untitled", n=tenant_id))
        net, prev_net = cur["approved"] - cur["left"], prev["approved"] - prev["left"]
        lines = [
            t(lang, "digest_title", title=title, start=first.strftime("%d.%m"), end=last.strftime("%d.%m")),
            "",
        ]
        if "channel" in chats:
            lines.append(
                t(
                    lang,
                    "digest_channel",
                    joins=fmt(cur["join"]),
                    joins_delta=delta(cur["join"], prev["join"]),
                    approved=fmt(cur["approved"]),
                    left=fmt(cur["left"]),
                    net=signed(net),
                    net_before=signed(prev_net),
                )
            )
        if "group" in chats:
            lines.append(
                t(
                    lang,
                    "digest_chat",
                    messages=fmt(cur["grp_msg"]),
                    messages_delta=delta(cur["grp_msg"], prev["grp_msg"]),
                    active=fmt(active),
                    joined=fmt(cur["grp_join"]),
                )
            )
            lines.append(
                t(
                    lang,
                    "digest_mod",
                    deleted=fmt(sum(cur[kind] for kind in MODERATION_KINDS)),
                    mutes=fmt(cur["mod_mute"]),
                    kicked=fmt(cur["captcha_kick"]),
                )
            )
            top = await self.repo.top_users(tenant_id, 7)
            if top:
                names = ", ".join(f"{escape(name)} ({fmt(n)})" for name, n in top[:3])
                lines.append(t(lang, "digest_top", names=names))
        lines += ["", t(lang, "digest_hint")]
        return "\n".join(lines)

    async def send(self, bot: Bot, tenant_id: int) -> bool:
        owner_id = await self.repo.owner_of(tenant_id)
        lang = await self.tenants.lang_of(owner_id)
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton(t(lang, "btn_open_panel"), callback_data=f"t{tenant_id}:m")]]
        )
        try:
            await bot.send_message(
                owner_id, await self.build(tenant_id, lang), parse_mode=ParseMode.HTML, reply_markup=keyboard
            )
            return True
        except Forbidden:
            return False
        except TelegramError as e:
            logger.warning(f"Weekly digest not delivered to {owner_id}: {e}")
            return False

    async def send_due(self, bot: Bot, now: datetime | None = None) -> int:
        now = now or local_now()
        if now.weekday() != DIGEST_WEEKDAY or now.hour < DIGEST_HOUR:
            return 0
        week = week_key(now)
        sent = 0
        for row in await self.repo.all_tenants():
            tenant_id = row.id
            if not await self.repo.chats_of(tenant_id) or not (await self.repo.access(tenant_id)).active:
                continue
            if not await self.repo.enabled(tenant_id, "digest"):
                continue
            if await self.repo.setting(tenant_id, "digest_week") == week:
                continue
            await self.repo.set_setting(tenant_id, "digest_week", week)
            sent += int(await self.send(bot, tenant_id))
        return sent

    async def loop(self, bot: Bot) -> None:
        while True:
            try:
                sent = await self.send_due(bot)
                if sent:
                    logger.info(f"Weekly digests sent: {sent}")
            except Exception:
                logger.exception("Weekly digests failed")
            await asyncio.sleep(CHECK_INTERVAL)
