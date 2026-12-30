import contextlib
import logging
import time
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import SUGGEST_DAILY
from dobriy.i18n import t
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, fmt

logger = logging.getLogger("dobriy")

DECIDE_PREFIX = "sgd:"
PENDING_SECONDS = 3600


def suggest_url(bot: Bot, tenant_id: int) -> str:
    return f"https://t.me/{bot.username}?start=sg{tenant_id}"


def author(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{escape(name or str(user_id))}</a>'


class Suggestions:
    LEVEL = 1
    ACTIONS = ("sgpost", "sgunban")
    SCREENS = ("sg",)
    FIELDS = ()

    def __init__(self, repo: Repo, tenants: Tenants):
        self.repo = repo
        self.tenants = tenants

    async def _title(self, tenant_id: int) -> str:
        chats = await self.repo.chats_of(tenant_id)
        ref = chats.get("channel") or chats.get("group")
        return ref.title if ref else "Dobriy Manager"

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE, tenant_id: int) -> None:
        user = update.effective_user
        lang = await self.repo.setting(tenant_id, "lang") if await self.repo.owner_of(tenant_id) else "en"
        closed = (
            await self.repo.owner_of(tenant_id) is None
            or not await self.repo.enabled(tenant_id, "suggest")
            or not await self.repo.running(tenant_id)
            or await self.repo.suggester_banned(tenant_id, user.id)
        )
        if closed:
            await update.message.reply_text(t(lang, "sg_closed"))
            return
        context.user_data.pop("await", None)
        context.user_data["suggest"] = {"tenant": tenant_id, "at": time.time()}
        await update.message.reply_text(
            t(lang, "sg_prompt", title=escape(await self._title(tenant_id))), parse_mode=ParseMode.HTML
        )

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        pending = context.user_data.get("suggest")
        if not pending:
            return False
        message = update.message
        if (message.text or "").startswith("/") or message.successful_payment:
            return False
        context.user_data.pop("suggest", None)
        if time.time() - pending["at"] > PENDING_SECONDS:
            return False
        tenant_id = pending["tenant"]
        user = update.effective_user
        lang = await self.repo.setting(tenant_id, "lang")
        if await self.repo.suggester_banned(tenant_id, user.id) or not await self.repo.enabled(tenant_id, "suggest"):
            await message.reply_text(t(lang, "sg_closed"))
            return True
        if await self.repo.suggestions_today(tenant_id, user.id) >= SUGGEST_DAILY:
            await message.reply_text(t(lang, "sg_limit", n=SUGGEST_DAILY))
            return True
        suggestion_id = await self.repo.add_suggestion(
            tenant_id=tenant_id,
            user_id=user.id,
            name=user.full_name or "",
            chat_id=message.chat_id,
            message_id=message.message_id,
        )
        await self.repo.incr(tenant_id, "suggest_in")
        await message.reply_text(t(lang, "sg_sent"))
        await self._notify(context.bot, tenant_id, suggestion_id)
        logger.info(f"SUGGESTION | tenant={tenant_id} | id={suggestion_id} | user_id={user.id}")
        return True

    async def _notify(self, bot: Bot, tenant_id: int, suggestion_id: int) -> None:
        item = await self.repo.suggestion(suggestion_id)
        for manager in await self.tenants.managers(tenant_id, self.LEVEL):
            lang = await self.tenants.lang_of(manager)
            try:
                await bot.copy_message(manager, item.chat_id, item.message_id)
                await bot.send_message(
                    manager,
                    t(lang, "sg_new", id=item.id, author=author(item.user_id, item.name)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=self._decision_markup(lang, item.id),
                )
            except TelegramError as e:
                logger.info(f"Suggestion {item.id} not delivered to {manager}: {e}")

    @staticmethod
    def _decision_markup(lang: str, suggestion_id: int) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    button(t(lang, "btn_sg_publish"), f"{DECIDE_PREFIX}{suggestion_id}:pub"),
                    button(t(lang, "btn_sg_reject"), f"{DECIDE_PREFIX}{suggestion_id}:rej"),
                ],
                [button(t(lang, "btn_sg_ban"), f"{DECIDE_PREFIX}{suggestion_id}:ban")],
            ]
        )

    async def decide(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        user_id = query.from_user.id
        head, _, verdict = (query.data or "").removeprefix(DECIDE_PREFIX).partition(":")
        item = await self.repo.suggestion(int(head)) if head.isdigit() else None
        lang = await self.tenants.lang_of(user_id)
        if item is None or await self.tenants.level(user_id, item.tenant_id) < self.LEVEL:
            await query.answer(t(lang, "no_access"), show_alert=True)
            return
        if item.status != "pending":
            await query.answer(t(lang, "sg_already"), show_alert=True)
            return
        audience_lang = await self.repo.setting(item.tenant_id, "lang")
        if verdict == "pub":
            channel = (await self.repo.chats_of(item.tenant_id)).get("channel")
            if channel is None:
                await query.answer(t(lang, "warn_no_channel"), show_alert=True)
                return
            try:
                await context.bot.copy_message(channel.chat_id, item.chat_id, item.message_id)
            except TelegramError as e:
                await query.answer(t(lang, "po_publish_failed", error=str(e))[:190], show_alert=True)
                return
            status, result, reply = "published", "sg_done_published", "sg_author_published"
            await self.repo.incr(item.tenant_id, "suggest_pub")
        elif verdict in ("rej", "ban"):
            status, result, reply = "rejected", "sg_done_rejected", "sg_author_rejected"
            if verdict == "ban":
                await self.repo.ban_suggester(item.tenant_id, item.user_id)
                result = "sg_done_banned"
        else:
            await query.answer()
            return
        await self.repo.update_suggestion(item.id, status=status, decided_by=user_id, decided_at=time.time())
        await query.answer(t(lang, result))
        with contextlib.suppress(TelegramError):
            await query.edit_message_text(
                f"{t(lang, 'sg_new', id=item.id, author=author(item.user_id, item.name))}\n\n{t(lang, result)}",
                parse_mode=ParseMode.HTML,
            )
        if verdict != "ban" and await self.repo.enabled(item.tenant_id, "suggest_notify"):
            with contextlib.suppress(TelegramError):
                await context.bot.send_message(
                    item.user_id,
                    t(audience_lang, reply, title=escape(await self._title(item.tenant_id))),
                    parse_mode=ParseMode.HTML,
                )

    async def apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name = action.partition(":")[0]
        if name == "sgunban":
            count = await self.repo.clear_suggest_bans(tenant_id)
            return t(lang, "sg_unbanned", n=count), "sg"
        if name == "sgpost":
            channel = (await self.repo.chats_of(tenant_id)).get("channel")
            if channel is None:
                return t(lang, "warn_no_channel"), "sg"
            audience_lang = await self.repo.setting(tenant_id, "lang")
            keyboard = InlineKeyboardMarkup(
                [[InlineKeyboardButton(t(audience_lang, "btn_sg_suggest"), url=suggest_url(context.bot, tenant_id))]]
            )
            try:
                await context.bot.send_message(
                    channel.chat_id, t(audience_lang, "sg_channel_post"), reply_markup=keyboard
                )
            except TelegramError as e:
                return t(lang, "po_publish_failed", error=str(e))[:190], "sg"
            return t(lang, "po_published"), "sg"
        return "", "sg"

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        p = f"t{tenant_id}:"
        enabled = await self.repo.enabled(tenant_id, "suggest")
        notify = await self.repo.enabled(tenant_id, "suggest_notify")
        counts = await self.repo.suggestion_counts(tenant_id)
        lines = [
            f"<b>{t(lang, 'sg_title')}</b>",
            "",
            t(lang, "sg_intro"),
            "",
            t(lang, "sg_stats", total=fmt(sum(counts.values())), published=fmt(counts["published"])),
        ]
        if enabled:
            lines += ["", t(lang, "sg_link"), f"<code>{suggest_url(bot, tenant_id)}</code>"]
        rows = [
            [button(f"{t(lang, 'tg_suggest')}: {t(lang, 'on' if enabled else 'off')}", p + "tg:suggest:sg")],
            [
                button(
                    f"{t(lang, 'tg_suggest_notify')}: {t(lang, 'on' if notify else 'off')}", p + "tg:suggest_notify:sg"
                )
            ],
        ]
        if enabled:
            rows.append([button(t(lang, "btn_sg_post"), p + "sgpost")])
        rows.append([button(t(lang, "btn_sg_unban"), p + "sgunban")])
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)
