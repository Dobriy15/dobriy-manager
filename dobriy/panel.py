import asyncio
import logging
from datetime import datetime, timedelta
from html import escape

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from dobriy import charts
from dobriy.antiraid import AntiRaid, raid_active
from dobriy.billing import Billing, date_text, discount, stars
from dobriy.config import (
    APPROVE_DELAY_CHOICES,
    BUTTONS_MAX,
    CHANNEL_RIGHTS,
    CHANNEL_TYPES,
    GROUP_RIGHTS,
    LANGUAGES,
    PLANS,
    REF_REWARD_DAYS,
    REF_TRIAL_BONUS_DAYS,
    RULES_MAX_LENGTH,
    TRIAL_DAYS,
    WELCOME_MAX_LENGTH,
    local_now,
)
from dobriy.i18n import LANGUAGE_NAMES, t
from dobriy.join_requests import BULK_PER_MINUTE, welcome_text
from dobriy.moderation import Moderator
from dobriy.posts import Posts
from dobriy.repo import Repo
from dobriy.tenants import LEVELS, Tenants
from dobriy.ui import Screen, button, delay_label, fmt, parse_button, percent
from dobriy.welcome import rules_text

logger = logging.getLogger("dobriy")

PERIODS = {"1": (1, "period_today"), "7": (7, "period_7"), "30": (30, "period_30"), "0": (None, "period_all")}
TOGGLES = (
    "auto_approve",
    "welcome",
    "moderation",
    "mod_links",
    "mod_forwards",
    "mod_stopwords",
    "mod_flood",
    "mod_channels",
    "mod_mute",
    "group_welcome",
    "captcha",
    "antiraid",
    "digest",
)
EDIT_SCREENS = {
    "welcome_text": "wl",
    "video_note": "wl",
    "button": "wl",
    "rules": "ru",
    "sw_add": "sw",
    "sw_del": "sw",
    "ln_add": "ln",
    "post_new": "po",
    "announce": "an",
    "post_button": "po",
    "post_date": "pl",
    "pf_twitch": "pf",
    "pf_youtube": "pf",
    "pf_kick": "pf",
    "pf_link": "pf",
    "live_text": "pf",
    "sc_add": "sc",
    "gw_prize": "gw",
    "link_new": "lk",
    "link_cost": "lk",
    "paid_price": "pd",
    "fn_step": "fn",
    "fs_button": "fn",
    "bc_new": "bc",
    "bc_button": "bc",
    "bc_date": "bc",
    "feed_url": "rs",
}
EXTRA_TOGGLES = (
    "auto_announce",
    "yt_videos",
    "clips_digest",
    "schedule_today",
    "schedule_remind",
    "lead_button",
    "suggest",
    "suggest_notify",
)
MODERATOR, EDITOR, OWNER = 1, 2, 3
PANEL_LEVELS = {
    "m": MODERATOR,
    "ch": MODERATOR,
    "gr": MODERATOR,
    "st": MODERATOR,
    "chart": MODERATOR,
    "ul": MODERATOR,
    "md": MODERATOR,
    "set": MODERATOR,
    "ru": MODERATOR,
    "sw": MODERATOR,
    "ln": MODERATOR,
    "rureset": MODERATOR,
    "lnclr": MODERATOR,
    "raidoff": MODERATOR,
    "wl": EDITOR,
    "vndel": EDITOR,
    "btdel": EDITOR,
    "delay": EDITOR,
    "apall": EDITOR,
}
FIELD_LEVELS = {
    "rules": MODERATOR,
    "sw_add": MODERATOR,
    "sw_del": MODERATOR,
    "ln_add": MODERATOR,
    "welcome_text": EDITOR,
    "video_note": EDITOR,
    "button": EDITOR,
}
TOGGLE_LEVELS = {
    "moderation": MODERATOR,
    "mod_links": MODERATOR,
    "mod_forwards": MODERATOR,
    "mod_stopwords": MODERATOR,
    "mod_flood": MODERATOR,
    "mod_channels": MODERATOR,
    "mod_mute": MODERATOR,
    "group_welcome": MODERATOR,
    "captcha": MODERATOR,
    "antiraid": MODERATOR,
    "suggest": MODERATOR,
    "suggest_notify": MODERATOR,
    "auto_approve": EDITOR,
    "welcome": EDITOR,
    "lead_button": EDITOR,
    "auto_announce": EDITOR,
    "yt_videos": EDITOR,
    "clips_digest": EDITOR,
    "schedule_today": EDITOR,
    "schedule_remind": EDITOR,
}
WEEKDAYS = ("wd_mon", "wd_tue", "wd_wed", "wd_thu", "wd_fri", "wd_sat", "wd_sun")
CHART_DAYS = {"7": 7, "30": 30, "0": 90, "1": 7}


class Panel:
    def __init__(
        self,
        repo: Repo,
        tenants: Tenants,
        moderator: Moderator,
        billing: Billing,
        posts: Posts,
        antiraid: AntiRaid,
        sections: tuple = (),
        vip=None,
        team=None,
        audience=None,
        suggestions=None,
        joins=None,
    ):
        self.repo = repo
        self.tenants = tenants
        self.moderator = moderator
        self.billing = billing
        self.posts = posts
        self.antiraid = antiraid
        self.sections = (posts, *sections)
        self.vip = vip
        self.team = team
        self.audience = audience
        self.suggestions = suggestions
        self.joins = joins
        self.levels = dict(PANEL_LEVELS)
        self.field_levels = dict(FIELD_LEVELS)
        for section in self.sections:
            level = getattr(section, "LEVEL", EDITOR)
            for name in (*section.ACTIONS, *section.SCREENS):
                self.levels[name] = level
            for field in section.FIELDS:
                self.field_levels[field] = level

    def required(self, action: str) -> int:
        name, _, arg = action.partition(":")
        key = arg.partition(":")[0]
        if name in ("ed", "ask"):
            return self.field_levels.get(key, OWNER)
        if name == "tg":
            return TOGGLE_LEVELS.get(key, OWNER)
        return self.levels.get(name, OWNER)

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        context.user_data.pop("await", None)
        payload = context.args[0] if getattr(context, "args", None) else ""
        referrer = int(payload[3:]) if payload.startswith("ref") and payload[3:].isdigit() else None
        new_user = referrer is not None and not await self.repo.tenants_of(user.id)
        if new_user and await self.repo.add_referral(user.id, referrer):
            logger.info(f"REFERRAL | user_id={user.id} | referrer={referrer}")
        if payload.startswith("vip") and payload[3:].isdigit() and self.vip is not None:
            await self.vip.start(update, context, int(payload[3:]))
            return
        if payload.startswith("sg") and payload[2:].isdigit() and self.suggestions is not None:
            await self.suggestions.start(update, context, int(payload[2:]))
            return
        if payload.startswith("s") and payload[1:].partition("_")[0].isdigit() and self.audience is not None:
            await self.audience.subscribe(update, context, payload[1:])
            return
        if (
            payload.startswith("tm")
            and self.team is not None
            and not await self.team.accept(update, context, payload[2:])
        ):
            return
        if await self.repo.user_lang(user.id) is None:
            text, keyboard = self._language_screen(await self.tenants.lang_of(user.id, user.language_code), "lang")
        else:
            text, keyboard = await self._home(context.bot, user.id)
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=keyboard, disable_web_page_preview=True
        )

    async def cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        lang = await self.tenants.lang_of(update.effective_user.id, update.effective_user.language_code)
        context.user_data.pop("await", None)
        await update.message.reply_text(t(lang, "cancelled"))

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        user_id = query.from_user.id
        data = query.data or "home"
        notice = ""

        if data.startswith("lang:"):
            await self.repo.set_user_lang(user_id, data.removeprefix("lang:"))
            screen = await self._home(context.bot, user_id)
        elif data == "home_lang":
            screen = self._language_screen(await self.tenants.lang_of(user_id), "lang")
        elif data == "home":
            screen = await self._home(context.bot, user_id)
        elif data.startswith("t") and ":" in data and data[1:].partition(":")[0].isdigit():
            head, _, action = data.partition(":")
            tenant_id = int(head[1:])
            lang = await self.tenants.lang_of(user_id)
            role = await self.tenants.role_of(user_id, tenant_id)
            if role is None or LEVELS[role] < self.required(action):
                await query.answer(t(lang, "no_access"), show_alert=True)
                return
            notice, target = await self._apply(context, user_id, tenant_id, lang, action)
            lang = await self.tenants.lang_of(user_id)
            if LEVELS[role] < self.required(target):
                target = "m"
            screen = await self.render(context.bot, tenant_id, lang, target, role)
        else:
            await query.answer()
            return

        await query.answer(notice or None)
        try:
            await query.edit_message_text(
                screen[0], parse_mode=ParseMode.HTML, reply_markup=screen[1], disable_web_page_preview=True
            )
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                raise

    async def _apply(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, tenant_id: int, lang: str, action: str
    ) -> tuple[str, str]:
        name, _, arg = action.partition(":")
        for section in self.sections:
            if name in section.ACTIONS:
                return await section.apply(context, user_id, tenant_id, lang, action)
        if name == "raidoff":
            await self.antiraid.unlock(context.bot, tenant_id)
            return t(lang, "raid_off_done"), "m"
        if name == "chart" and arg.partition(":")[0] in ("ch", "gr"):
            kind, _, period = arg.partition(":")
            sent = await self.send_chart(context.bot, user_id, tenant_id, lang, kind, period)
            return t(lang, "chart_sent" if sent else "chart_empty"), f"st:{period}"
        if name == "apall" and self.joins is not None:
            if not (await self.repo.access(tenant_id)).active:
                return t(lang, "po_access"), "m"
            count = await self.joins.approve_all(context.bot, tenant_id, user_id)
            if count < 0:
                return t(lang, "bulk_running"), "m"
            if not count:
                return t(lang, "bulk_none"), "m"
            return t(lang, "bulk_started", n=fmt(count), minutes=count // BULK_PER_MINUTE + 1), "m"
        if name == "ctype" and arg in CHANNEL_TYPES:
            await self.repo.set_setting(tenant_id, "channel_type", arg)
            return t(lang, "saved"), "m"
        if name == "pause":
            running = await self.repo.toggle(tenant_id, "bot_enabled")
            return t(lang, "toast_running" if running else "toast_paused"), "m"
        key, _, back = arg.partition(":")
        if name == "tg" and key in TOGGLES + EXTRA_TOGGLES + ("bot_enabled",):
            value = await self.repo.toggle(tenant_id, key)
            return f"{t(lang, 'tg_' + key)}: {t(lang, 'on' if value else 'off')}", back or "set"
        if name == "delay":
            current = int(await self.repo.setting(tenant_id, "approve_delay"))
            choices = list(APPROVE_DELAY_CHOICES)
            following = choices[(choices.index(current) + 1) % len(choices)] if current in choices else choices[0]
            await self.repo.set_setting(tenant_id, "approve_delay", str(following))
            return t(lang, "delay_label", delay=delay_label(lang, following)), "set"
        if name == "ed" and arg in EDIT_SCREENS:
            context.user_data["await"] = {"tenant": tenant_id, "field": arg}
            return "", f"ask:{arg}"
        if name == "vndel":
            await self.repo.set_setting(tenant_id, "video_note", "")
            return t(lang, "saved"), "wl"
        if name == "btdel":
            buttons = await self.repo.json_setting(tenant_id, "buttons")
            if arg.isdigit() and int(arg) < len(buttons):
                buttons.pop(int(arg))
                await self.repo.set_json_setting(tenant_id, "buttons", buttons)
            return t(lang, "saved"), "wl"
        if name == "rureset":
            await self.repo.set_setting(tenant_id, "rules", "")
            return t(lang, "saved"), "ru"
        if name == "lnclr":
            await self.repo.set_json_setting(tenant_id, "allowed_links", [])
            return t(lang, "saved"), "ln"
        if name == "al" and arg in LANGUAGES:
            await self.repo.set_setting(tenant_id, "lang", arg)
            return t(lang, "saved"), "set"
        if name == "ul" and arg in LANGUAGES:
            await self.repo.set_user_lang(user_id, arg)
            return "", "m"
        if name == "renew" and arg in ("on", "off"):
            changed = await self.billing.set_auto_renew(context.bot, tenant_id, arg == "on")
            if not changed:
                return t(lang, "renew_failed"), "sub"
            return t(lang, "renew_on_done" if arg == "on" else "renew_off_done"), "sub"
        return "", action

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        pending = context.user_data.get("await")
        if not pending or pending["field"] == "video_note":
            return
        user_id = update.effective_user.id
        tenant_id, field = pending["tenant"], pending["field"]
        lang = await self.tenants.lang_of(user_id)
        if not await self.tenants.can_manage(user_id, tenant_id):
            context.user_data.pop("await", None)
            return

        error = await self._save_text(tenant_id, field, (update.message.text or "").strip(), lang)
        if error:
            await update.message.reply_text(error)
            return
        context.user_data.pop("await", None)
        text, keyboard = await self.render(context.bot, tenant_id, lang, EDIT_SCREENS[field])
        await update.message.reply_text(
            f"{t(lang, 'saved')}\n\n{text}",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )

    async def _save_text(self, tenant_id: int, field: str, text: str, lang: str) -> str | None:
        if not text:
            return t(lang, "empty")
        if field == "welcome_text":
            if len(text) > WELCOME_MAX_LENGTH:
                return t(lang, "too_long", length=len(text), max=WELCOME_MAX_LENGTH)
            await self.repo.set_setting(tenant_id, "welcome_text", text)
        elif field == "rules":
            if len(text) > RULES_MAX_LENGTH:
                return t(lang, "too_long", length=len(text), max=RULES_MAX_LENGTH)
            await self.repo.set_setting(tenant_id, "rules", text)
        elif field == "button":
            parsed = parse_button(text)
            if parsed is None:
                return t(lang, "bad_button")
            buttons = await self.repo.json_setting(tenant_id, "buttons")
            if len(buttons) >= BUTTONS_MAX:
                return t(lang, "buttons_full", max=BUTTONS_MAX)
            await self.repo.set_json_setting(tenant_id, "buttons", buttons + [parsed])
        elif field in ("sw_add", "sw_del"):
            words = [line.strip().lower() for line in text.splitlines() if line.strip()]
            if field == "sw_add":
                await self.repo.add_stopwords(tenant_id, words)
            else:
                await self.repo.remove_stopwords(tenant_id, words)
            self.moderator.forget_stopwords(tenant_id)
        elif field == "ln_add":
            links = [line.strip() for line in text.splitlines() if line.strip()]
            current = await self.repo.json_setting(tenant_id, "allowed_links")
            await self.repo.set_json_setting(tenant_id, "allowed_links", list(dict.fromkeys(current + links)))
        return None

    async def handle_video_note(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        pending = context.user_data.get("await")
        if not pending or pending["field"] != "video_note":
            return
        user_id = update.effective_user.id
        tenant_id = pending["tenant"]
        if not await self.tenants.can_manage(user_id, tenant_id):
            return
        lang = await self.tenants.lang_of(user_id)
        await self.repo.set_setting(tenant_id, "video_note", update.message.video_note.file_id)
        context.user_data.pop("await", None)
        text, keyboard = await self.render(context.bot, tenant_id, lang, "wl")
        await update.message.reply_text(
            f"{t(lang, 'saved')}\n\n{text}", parse_mode=ParseMode.HTML, reply_markup=keyboard
        )

    async def _home(self, bot: Bot, user_id: int) -> Screen:
        lang = await self.tenants.lang_of(user_id)
        tenant_ids = await self.repo.tenants_of(user_id)
        tenant_ids += [tid for tid in await self.repo.team_tenants(user_id) if tid not in tenant_ids]
        if not tenant_ids:
            return self._onboarding(bot, lang)
        if len(tenant_ids) == 1:
            role = await self.tenants.role_of(user_id, tenant_ids[0]) or "moderator"
            return await self.render(bot, tenant_ids[0], lang, "m", role)
        rows = []
        for tenant_id in tenant_ids:
            chats = await self.repo.chats_of(tenant_id)
            title = chats.get("channel") or chats.get("group")
            rows.append([button(title.title if title else t(lang, "tenant_untitled", n=tenant_id), f"t{tenant_id}:m")])
        rows.append([InlineKeyboardButton(t(lang, "btn_add_channel"), url=self._add_url(bot, "channel"))])
        return t(lang, "choose_channel"), InlineKeyboardMarkup(rows)

    def _onboarding(self, bot: Bot, lang: str) -> Screen:
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(t(lang, "btn_add_channel"), url=self._add_url(bot, "channel"))],
                [InlineKeyboardButton(t(lang, "btn_add_group"), url=self._add_url(bot, "group"))],
                [button(t(lang, "btn_check"), "home")],
                [button(t(lang, "btn_language"), "home_lang")],
            ]
        )
        return f"{t(lang, 'onboard_text')}\n\n{t(lang, 'onboard_trial', days=TRIAL_DAYS)}", keyboard

    @staticmethod
    def _add_url(bot: Bot, kind: str) -> str:
        if kind == "channel":
            return f"https://t.me/{bot.username}?startchannel&admin={CHANNEL_RIGHTS}"
        return f"https://t.me/{bot.username}?startgroup&admin={GROUP_RIGHTS}"

    @staticmethod
    def _language_screen(lang: str, prefix: str) -> Screen:
        rows = [[button(LANGUAGE_NAMES[code], f"{prefix}:{code}")] for code in LANGUAGES]
        return t(lang, "choose_language"), InlineKeyboardMarkup(rows)

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str, role: str = "owner") -> Screen:
        kind, _, arg = screen.partition(":")
        p = f"t{tenant_id}:"
        if kind == "ty":
            return self._type_screen(tenant_id, lang, back=True)
        if kind == "ch":
            return await self._channel_screen(bot, tenant_id, lang, arg)
        if kind == "gr":
            return await self._group_screen(bot, tenant_id, lang, arg)
        if kind == "md":
            return await self._moderation_screen(tenant_id, lang, arg)
        if kind == "set":
            return await self._settings_screen(tenant_id, lang, role)
        if kind == "wl":
            return await self._welcome_screen(tenant_id, lang)
        if kind == "ru":
            return await self._rules_screen(tenant_id, lang)
        if kind == "sw":
            return await self._stopwords_screen(tenant_id, lang)
        if kind == "ln":
            return await self._links_screen(tenant_id, lang)
        if kind == "al":
            _, keyboard = self._language_screen(lang, f"{p}al")
            return t(lang, "al_title"), InlineKeyboardMarkup(
                keyboard.inline_keyboard + ((button(t(lang, "btn_back"), p + "set"),),)
            )
        if kind == "ul":
            text, keyboard = self._language_screen(lang, f"{p}ul")
            return text, InlineKeyboardMarkup(keyboard.inline_keyboard + ((button(t(lang, "btn_back"), p + "m"),),))
        if kind == "con":
            return await self._connection_screen(bot, tenant_id, lang)
        if kind == "sub":
            return await self._subscription_screen(tenant_id, lang)
        if kind == "pay" and arg in PLANS:
            return await self._pay_screen(bot, tenant_id, lang, arg)
        for section in self.sections:
            if kind in section.SCREENS:
                return await section.render(bot, tenant_id, lang, screen)
        if kind == "st":
            return await self._analytics_screen(tenant_id, lang, arg or "30")
        if kind == "rf":
            return await self._referral_screen(bot, tenant_id, lang)
        if kind == "ask":
            back = EDIT_SCREENS.get(arg, "set")
            return t(lang, f"ask_{arg}"), InlineKeyboardMarkup([[button(t(lang, "btn_back"), p + back)]])
        if role == "owner" and not await self.repo.setting(tenant_id, "channel_type"):
            return self._type_screen(tenant_id, lang)
        return await self._main_screen(bot, tenant_id, lang, role)

    def _type_screen(self, tenant_id: int, lang: str, back: bool = False) -> Screen:
        p = f"t{tenant_id}:"
        rows = [
            [button(t(lang, f"ct_{a}"), f"{p}ctype:{a}"), button(t(lang, f"ct_{b}"), f"{p}ctype:{b}")]
            for a, b in zip(CHANNEL_TYPES[::2], CHANNEL_TYPES[1::2], strict=True)
        ]
        if back:
            rows.append([button(t(lang, "btn_back"), p + "set")])
        return f"<b>{t(lang, 'ct_title')}</b>\n\n{t(lang, 'ct_intro')}", InlineKeyboardMarkup(rows)

    async def _main_screen(self, bot: Bot, tenant_id: int, lang: str, role: str = "owner") -> Screen:
        p = f"t{tenant_id}:"
        level = LEVELS[role]
        chats = await self.repo.chats_of(tenant_id)
        channel, group = chats.get("channel"), chats.get("group")
        s = await self.repo.period(tenant_id, 1)
        enabled = await self.repo.enabled(tenant_id, "bot_enabled")
        auto = await self.repo.enabled(tenant_id, "auto_approve")
        delay = int(await self.repo.setting(tenant_id, "approve_delay"))
        deleted = s["mod_link"] + s["mod_forward"] + s["mod_stopword"] + s["mod_channel"] + s["mod_flood"]

        title = escape(channel.title if channel else group.title if group else "Dobriy Manager")
        access = await self.repo.access(tenant_id)
        if not access.active:
            status = t(lang, "status_expired")
        else:
            status = t(lang, "status_running" if enabled else "status_paused")
        lines = [
            f"<b>{title}</b>",
            "",
            status,
            self._access_line(access, lang),
            t(lang, "line_auto_on", delay=delay_label(lang, delay)) if auto else t(lang, "line_auto_off"),
            t(
                lang,
                "line_moderation",
                state=t(lang, "on" if await self.repo.enabled(tenant_id, "moderation") else "off"),
            ),
            "",
            f"<b>{t(lang, 'today')}</b>",
            t(lang, "sum_channel", joins=fmt(s["join"]), approved=fmt(s["approved"]), left=fmt(s["left"])),
            t(lang, "sum_chat", messages=fmt(s["grp_msg"]), people=fmt(await self.repo.active_users(tenant_id, 1))),
            t(lang, "sum_mod", deleted=fmt(deleted), mutes=fmt(s["mod_mute"])),
        ]
        lines += await self._warnings(tenant_id, lang)
        rows = []
        waiting = await self.repo.waiting_count(tenant_id)
        if self.joins is not None and self.joins.bulk_running(tenant_id):
            lines += ["", t(lang, "bulk_in_progress", n=fmt(waiting))]
        elif waiting:
            lines += ["", t(lang, "ch_waiting", n=fmt(waiting))]
            if level >= EDITOR:
                rows.append([button(t(lang, "btn_approve_all", n=fmt(waiting)), p + "apall")])
        if await raid_active(self.repo, tenant_id):
            lines += ["", t(lang, "raid_active")]
            rows.append([button(t(lang, "btn_raid_off"), p + "raidoff")])
        streamer = await self.repo.setting(tenant_id, "channel_type") == "streamer"
        layout = [
            [("btn_channel", "ch:1"), ("btn_chat", "gr:1")],
            [("btn_analytics", "st:30"), ("btn_moderation", "md:1")],
            [("btn_posts", "po"), ("btn_audience", "au")],
            [("btn_giveaways", "gw"), ("btn_suggest", "sg")],
            [("btn_paid", "pd"), ("btn_team", "tm")],
            [("btn_streams", "pf"), ("btn_vip", "vp")] if streamer else [],
            [("btn_settings", "set"), ("btn_pause" if enabled else "btn_resume", "pause")],
            [("btn_subscription", "sub"), ("btn_referral", "rf")],
            [("btn_connect", "con"), ("btn_language", "ul")],
            [("btn_refresh", "m")],
        ]
        for row in layout:
            allowed = [button(t(lang, key), p + target) for key, target in row if self.required(target) <= level]
            if allowed:
                rows.append(allowed)
        if role != "owner" or len(await self.repo.tenants_of(await self.repo.owner_of(tenant_id))) > 1:
            rows.append([button(t(lang, "btn_my_channels"), "home")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _analytics_screen(self, tenant_id: int, lang: str, period: str) -> Screen:
        p = f"t{tenant_id}:"
        period = period if period in ("7", "30", "0") else "30"
        days, label = PERIODS[period]
        span = days or max(
            1,
            (
                local_now() - datetime.fromtimestamp((await self.repo.tenant(tenant_id)).created_at, local_now().tzinfo)
            ).days
            + 1,
        )
        chats = await self.repo.chats_of(tenant_id)
        s = await self.repo.period(tenant_id, days)
        lines = [f"<b>{t(lang, 'st_title')}</b>", t(lang, "period_label", label=t(lang, label))]
        if "channel" in chats:
            retention = await self.repo.retention(tenant_id, days)
            join_hours = await self.repo.hourly("joins", tenant_id, days)
            weekdays = await self.repo.weekdays(tenant_id, "join", days)
            delivered = s["welcome_sent"] + s["welcome_failed"]
            lines += [
                "",
                f"<b>{t(lang, 'st_channel')}</b>",
                t(lang, "st_joins_avg", n=fmt(s["join"]), avg=f"{s['join'] / span:.1f}"),
                t(lang, "st_conversion", share=percent(s["approved"], s["join"])),
                t(lang, "st_welcome_rate", share=percent(s["welcome_sent"], delivered)),
                t(lang, "st_growth", n=("+" if s["approved"] >= s["left"] else "") + fmt(s["approved"] - s["left"])),
                t(
                    lang,
                    "st_retention",
                    joined=fmt(retention["joined"]),
                    stayed=percent(retention["joined"] - retention["left"], retention["joined"]),
                ),
                t(lang, "st_left_early", day=fmt(retention["left_1d"]), week=fmt(retention["left_7d"])),
            ]
            if any(join_hours):
                peak = max(range(24), key=join_hours.__getitem__)
                lines.append(t(lang, "st_join_peak", hours=f"{peak:02d}:00–{(peak + 1) % 24:02d}:00"))
            if any(weekdays):
                lines.append(t(lang, "st_best_weekday", day=t(lang, WEEKDAYS[max(range(7), key=weekdays.__getitem__)])))
        if "group" in chats:
            active = await self.repo.active_users(tenant_id, days)
            newcomers, wrote = await self.repo.activation(tenant_id, days)
            weekdays = await self.repo.weekdays(tenant_id, "grp_msg", days)
            peak = await self.repo.peak_hour(tenant_id, days)
            lines += [
                "",
                f"<b>{t(lang, 'st_chat')}</b>",
                t(lang, "st_messages_avg", n=fmt(s["grp_msg"]), avg=f"{s['grp_msg'] / span:.0f}"),
                t(lang, "st_per_member", n=f"{s['grp_msg'] / active:.1f}" if active else "0"),
                t(lang, "st_activation", joined=fmt(newcomers), wrote=fmt(wrote), share=percent(wrote, newcomers)),
                t(lang, "st_chat_churn", left=fmt(s["grp_left"]), joined=fmt(s["grp_join"])),
            ]
            if peak is not None:
                lines.append(t(lang, "gr_peak", hours=f"{peak:02d}:00–{(peak + 1) % 24:02d}:00"))
            if any(weekdays):
                lines.append(t(lang, "st_best_weekday", day=t(lang, WEEKDAYS[max(range(7), key=weekdays.__getitem__)])))
            checks = s["captcha_pass"] + s["captcha_kick"]
            lines += [
                "",
                f"<b>{t(lang, 'st_protection')}</b>",
                t(
                    lang,
                    "st_captcha",
                    passed=fmt(s["captcha_pass"]),
                    kicked=fmt(s["captcha_kick"]),
                    share=percent(s["captcha_pass"], checks),
                ),
                t(lang, "st_raids", n=fmt(s["raid"])),
            ]
        lines += ["", t(lang, "st_posts", n=fmt(s["post_sent"]))]
        periods = [
            button(f"[{t(lang, PERIODS[code][1])}]" if code == period else t(lang, PERIODS[code][1]), f"{p}st:{code}")
            for code in ("7", "30", "0")
        ]
        rows = [periods]
        chart_row = []
        if "channel" in chats:
            chart_row.append(button(t(lang, "btn_chart_channel"), f"{p}chart:ch:{period}"))
        if "group" in chats:
            chart_row.append(button(t(lang, "btn_chart_chat"), f"{p}chart:gr:{period}"))
        if chart_row:
            rows.append(chart_row)
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def send_chart(self, bot: Bot, user_id: int, tenant_id: int, lang: str, kind: str, period: str) -> bool:
        days = CHART_DAYS.get(period, 30)
        chats = await self.repo.chats_of(tenant_id)
        ref = chats.get("channel" if kind == "ch" else "group")
        if ref is None:
            return False
        title = f"{ref.title} · {t(lang, 'chart_days', n=days)}"
        if kind == "ch":
            daily = await self.repo.daily(tenant_id, ("join", "approved", "left"), days)
            if not any(daily["join"]) and not any(daily["left"]):
                return False
            labels = {
                "requests": t(lang, "chart_requests"),
                "join": t(lang, "chart_join"),
                "left": t(lang, "chart_left"),
                "growth": t(lang, "chart_growth"),
                "hours": t(lang, "chart_join_hours"),
            }
            hours = await self.repo.hourly("joins", tenant_id, days)
            image = await asyncio.to_thread(charts.channel_chart, title, labels, daily, hours)
        else:
            daily = await self.repo.daily(tenant_id, ("grp_msg",), days)
            if not any(daily["grp_msg"]):
                return False
            labels = {
                "messages": t(lang, "chart_messages"),
                "active": t(lang, "chart_active"),
                "hours": t(lang, "chart_message_hours"),
            }
            active = await self.repo.daily_active(tenant_id, days)
            hours = await self.repo.hourly("messages", tenant_id, days)
            image = await asyncio.to_thread(charts.chat_chart, title, labels, daily, active, hours)
        await bot.send_photo(user_id, InputFile(image, filename="chart.png"), caption=title)
        return True

    async def _referral_screen(self, bot: Bot, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        owner_id = await self.repo.owner_of(tenant_id)
        invited, paid = await self.repo.referral_counts(owner_id)
        link = f"https://t.me/{bot.username}?start=ref{owner_id}"
        lines = [
            f"<b>{t(lang, 'rf_title')}</b>",
            "",
            t(lang, "rf_how", bonus=REF_TRIAL_BONUS_DAYS, reward=REF_REWARD_DAYS),
            "",
            t(lang, "rf_link"),
            f"<code>{link}</code>",
            "",
            t(lang, "rf_stats", invited=invited, paid=paid, days=paid * REF_REWARD_DAYS),
        ]
        rows = [
            [InlineKeyboardButton(t(lang, "btn_rf_share"), url=f"https://t.me/share/url?url={link}")],
            [button(t(lang, "btn_back"), p + "m")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    @staticmethod
    def _access_line(access, lang: str) -> str:
        if access.kind == "owner":
            return t(lang, "access_owner")
        if access.kind == "free":
            return t(lang, "access_free")
        if not access.active:
            return t(lang, "access_expired", date=date_text(access.until))
        key = "access_trial" if access.kind == "trial" else "access_paid"
        return t(lang, key, date=date_text(access.until), days=access.days_left)

    async def _subscription_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        access = await self.repo.access(tenant_id)
        lines = [f"<b>{t(lang, 'sub_title')}</b>", "", self._access_line(access, lang)]
        if access.kind == "paid" and access.active and access.sub_charge_id:
            lines.append(t(lang, "renew_state_on" if access.recurring else "renew_state_off"))
        if not access.active:
            lines += ["", t(lang, "sub_expired_hint")]
        lines += [
            "",
            f"<b>{t(lang, 'sub_prices')}</b>",
            t(lang, "price_m1", stars=stars(PLANS["m1"]["stars"])),
            t(lang, "price_long", months=6, stars=stars(PLANS["m6"]["stars"]), discount=discount("m6")),
            t(lang, "price_long", months=12, stars=stars(PLANS["m12"]["stars"]), discount=discount("m12")),
            "",
            t(lang, "sub_hint"),
        ]
        rows = []
        if access.kind not in ("owner", "free"):
            if not access.recurring:
                rows.append([button(t(lang, "btn_buy_m1", stars=stars(PLANS["m1"]["stars"])), p + "pay:m1")])
            rows.append(
                [
                    button(t(lang, "btn_buy_long", months=6), p + "pay:m6"),
                    button(t(lang, "btn_buy_long", months=12), p + "pay:m12"),
                ]
            )
            if access.active and access.sub_charge_id:
                rows.append(
                    [
                        button(
                            t(lang, "btn_renew_off" if access.recurring else "btn_renew_on"),
                            p + ("renew:off" if access.recurring else "renew:on"),
                        )
                    ]
                )
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _pay_screen(self, bot: Bot, tenant_id: int, lang: str, plan: str) -> Screen:
        p = f"t{tenant_id}:"
        link = await self.billing.invoice_link(bot, tenant_id, plan, lang)
        key = "pay_m1" if PLANS[plan]["recurring"] else "pay_long"
        months = PLANS[plan]["days"] // 30
        text = t(lang, key, stars=stars(PLANS[plan]["stars"]), months=months)
        if PLANS[plan]["recurring"] is False and (await self.repo.access(tenant_id)).recurring:
            text += "\n\n" + t(lang, "pay_cancels_renew")
        rows = [
            [InlineKeyboardButton(t(lang, "btn_pay", stars=stars(PLANS[plan]["stars"])), url=link)],
            [button(t(lang, "btn_back"), p + "sub")],
        ]
        return text, InlineKeyboardMarkup(rows)

    async def _warnings(self, tenant_id: int, lang: str) -> list[str]:
        chats = await self.repo.chats_of(tenant_id)
        lines = []
        if "channel" not in chats:
            lines.append(t(lang, "warn_no_channel"))
        if "group" not in chats:
            lines.append(t(lang, "warn_no_group"))
        for ref in chats.values():
            if ref.chat_id in self.tenants.missing:
                rights = await self.tenants.missing_text(lang, ref.chat_id)
                lines.append(t(lang, "warn_rights", title=escape(ref.title), rights=rights))
        return [""] + lines if lines else []

    async def _connection_screen(self, bot: Bot, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        chats = await self.repo.chats_of(tenant_id)
        for ref in chats.values():
            await self.tenants.check_rights(bot, ref)
        none = t(lang, "not_connected")
        lines = [
            f"<b>{t(lang, 'con_title')}</b>",
            "",
            t(lang, "con_channel", title=escape(chats["channel"].title) if "channel" in chats else none),
            t(lang, "con_group", title=escape(chats["group"].title) if "group" in chats else none),
            "",
            t(lang, "con_hint"),
        ]
        lines += await self._warnings(tenant_id, lang)
        rows = [
            [InlineKeyboardButton(t(lang, "btn_add_channel"), url=self._add_url(bot, "channel"))],
            [InlineKeyboardButton(t(lang, "btn_add_group"), url=self._add_url(bot, "group"))],
            [button(t(lang, "btn_check"), p + "con")],
            [button(t(lang, "btn_back"), p + "m")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _period_keyboard(self, tenant_id: int, lang: str, kind: str, current: str) -> InlineKeyboardMarkup:
        current = current if current in PERIODS else "1"
        periods = [
            button(f"[{t(lang, key)}]" if code == current else t(lang, key), f"t{tenant_id}:{kind}:{code}")
            for code, (_, key) in PERIODS.items()
        ]
        return InlineKeyboardMarkup([periods[:2], periods[2:], [button(t(lang, "btn_back"), f"t{tenant_id}:m")]])

    @staticmethod
    async def _member_count(bot: Bot, chat_id: int) -> str | None:
        try:
            return fmt(await bot.get_chat_member_count(chat_id))
        except TelegramError:
            return None

    async def _channel_screen(self, bot: Bot, tenant_id: int, lang: str, period: str) -> Screen:
        days, label = PERIODS.get(period, PERIODS["1"])
        channel = (await self.repo.chats_of(tenant_id)).get("channel")
        keyboard = self._period_keyboard(tenant_id, lang, "ch", period)
        if channel is None:
            return t(lang, "warn_no_channel"), keyboard
        s = await self.repo.period(tenant_id, days)
        balance = s["approved"] - s["left"]
        count = await self._member_count(bot, channel.chat_id) or t(lang, "no_data")
        lines = [
            f"<b>{escape(channel.title)}</b>",
            t(lang, "period_label", label=t(lang, label)),
            t(lang, "subscribers_now", n=count),
            "",
            t(lang, "ch_joins", n=fmt(s["join"])),
            t(lang, "ch_approved", n=fmt(s["approved"]), share=percent(s["approved"], s["join"])),
            t(lang, "ch_failed", n=fmt(s["approve_failed"])),
            t(lang, "ch_pending", n=fmt(await self.repo.pending_count(tenant_id))),
            t(lang, "ch_waiting", n=fmt(await self.repo.waiting_count(tenant_id))),
            t(lang, "ch_left", n=fmt(s["left"])),
            t(lang, "ch_balance", n=("+" if balance > 0 else "") + fmt(balance)),
            t(lang, "ch_welcome_failed", n=fmt(s["welcome_failed"])),
        ]
        if days == 7:
            lines += ["", f"<b>{t(lang, 'ch_by_day')}</b>"]
            for offset in range(7):
                day = local_now() - timedelta(days=offset)
                key = day.strftime("%Y-%m-%d")
                counts = [await self.repo.day_count(tenant_id, key, kind) for kind in ("join", "approved", "left")]
                lines.append(f"{day.strftime('%d.%m')}:  " + " / ".join(fmt(c) for c in counts))
        return "\n".join(lines), keyboard

    async def _group_screen(self, bot: Bot, tenant_id: int, lang: str, period: str) -> Screen:
        days, label = PERIODS.get(period, PERIODS["1"])
        group = (await self.repo.chats_of(tenant_id)).get("group")
        keyboard = self._period_keyboard(tenant_id, lang, "gr", period)
        if group is None:
            return t(lang, "warn_no_group"), keyboard
        s = await self.repo.period(tenant_id, days)
        active = await self.repo.active_users(tenant_id, days)
        peak = await self.repo.peak_hour(tenant_id, days)
        count = await self._member_count(bot, group.chat_id) or t(lang, "no_data")
        lines = [
            f"<b>{escape(group.title)}</b>",
            t(lang, "period_label", label=t(lang, label)),
            t(lang, "members_now", n=count),
            "",
            t(lang, "gr_messages", n=fmt(s["grp_msg"])),
            t(lang, "gr_active", n=fmt(active)),
            t(lang, "gr_avg", n=f"{s['grp_msg'] / active:.1f}" if active else "0"),
            t(lang, "gr_join", n=fmt(s["grp_join"])),
            t(lang, "gr_left", n=fmt(s["grp_left"])),
            t(lang, "gr_peak", hours=f"{peak:02d}:00–{(peak + 1) % 24:02d}:00")
            if peak is not None
            else t(lang, "gr_peak_none"),
        ]
        lines += self._ranking(t(lang, "gr_top"), await self.repo.top_users(tenant_id, days))
        return "\n".join(lines), keyboard

    async def _moderation_screen(self, tenant_id: int, lang: str, period: str) -> Screen:
        days, label = PERIODS.get(period, PERIODS["1"])
        s = await self.repo.period(tenant_id, days)
        lines = [f"<b>{t(lang, 'md_title')}</b>", t(lang, "period_label", label=t(lang, label))]
        if not (await self.repo.enabled(tenant_id, "moderation") and await self.repo.enabled(tenant_id, "bot_enabled")):
            lines.append(t(lang, "md_off"))
        lines += [
            "",
            t(lang, "md_link", n=fmt(s["mod_link"])),
            t(lang, "md_forward", n=fmt(s["mod_forward"])),
            t(lang, "md_stopword", n=fmt(s["mod_stopword"])),
            t(lang, "md_flood", n=fmt(s["mod_flood"])),
            t(lang, "md_channel", n=fmt(s["mod_channel"])),
            t(lang, "md_mute", n=fmt(s["mod_mute"])),
            t(lang, "md_captcha", passed=fmt(s["captcha_pass"]), kicked=fmt(s["captcha_kick"])),
        ]
        lines += self._ranking(t(lang, "md_top"), await self.repo.top_violators(tenant_id, days))
        lines += await self._warnings(tenant_id, lang)
        return "\n".join(lines), self._period_keyboard(tenant_id, lang, "md", period)

    @staticmethod
    def _ranking(title: str, rows: list[tuple[str, int]]) -> list[str]:
        if not rows:
            return []
        return ["", f"<b>{title}</b>"] + [f"{i}. {escape(name)} — {fmt(n)}" for i, (name, n) in enumerate(rows, 1)]

    async def _settings_screen(self, tenant_id: int, lang: str, role: str = "owner") -> Screen:
        p = f"t{tenant_id}:"
        level = LEVELS[role]
        enabled = await self.repo.enabled(tenant_id, "bot_enabled")
        delay = delay_label(lang, int(await self.repo.setting(tenant_id, "approve_delay")))
        rows = []
        if level >= OWNER:
            state = t(lang, "state_running" if enabled else "state_paused")
            rows.append([button(f"{t(lang, 'tg_bot_enabled')}: {state}", p + "tg:bot_enabled")])
        for key in TOGGLES:
            if self.required(f"tg:{key}") > level:
                continue
            state = t(lang, "on" if await self.repo.enabled(tenant_id, key) else "off")
            rows.append([button(f"{t(lang, 'tg_' + key)}: {state}", p + f"tg:{key}")])
            if key == "auto_approve":
                rows.append([button(t(lang, "delay_label", delay=delay), p + "delay")])
        extra = [
            [("btn_welcome", "wl"), ("btn_rules", "ru")],
            [("btn_stopwords", "sw"), ("btn_links", "ln")],
        ]
        for row in extra:
            allowed = [button(t(lang, key), p + target) for key, target in row if self.required(target) <= level]
            if allowed:
                rows.append(allowed)
        if level >= OWNER:
            kind = await self.repo.setting(tenant_id, "channel_type") or "other"
            rows += [
                [
                    button(
                        t(lang, "btn_audience_lang", name=LANGUAGE_NAMES[await self.repo.setting(tenant_id, "lang")]),
                        p + "al",
                    )
                ],
                [button(t(lang, "btn_channel_type", type=t(lang, f"ct_{kind}")), p + "ty")],
            ]
        rows.append([button(t(lang, "btn_back"), p + "m")])
        return f"<b>{t(lang, 'set_title')}</b>\n\n{t(lang, 'set_hint')}", InlineKeyboardMarkup(rows)

    async def _welcome_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        buttons = await self.repo.json_setting(tenant_id, "buttons")
        video = await self.repo.setting(tenant_id, "video_note")
        lines = [
            f"<b>{t(lang, 'wl_title')}</b>",
            "",
            f"<b>{t(lang, 'wl_text_label')}</b>",
            escape(await welcome_text(self.repo, tenant_id)),
            "",
            t(lang, "wl_video_on" if video else "wl_video_off"),
            "",
            f"<b>{t(lang, 'wl_buttons')}</b>",
        ]
        lines += [f"{i}. {escape(b['text'])} — {escape(b['url'])}" for i, b in enumerate(buttons, 1)] or [
            t(lang, "wl_no_buttons")
        ]
        rows = [
            [button(t(lang, "btn_edit_text"), p + "ed:welcome_text")],
            [button(t(lang, "btn_set_video"), p + "ed:video_note")],
        ]
        if video:
            rows.append([button(t(lang, "btn_del_video"), p + "vndel")])
        if len(buttons) < BUTTONS_MAX:
            rows.append([button(t(lang, "btn_add_button"), p + "ed:button")])
        rows += [[button(t(lang, "btn_del_button", name=b["text"]), p + f"btdel:{i}")] for i, b in enumerate(buttons)]
        rows.append([button(t(lang, "btn_back"), p + "set")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _rules_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        text = (
            f"<b>{t(lang, 'ru_title')}</b>\n\n{escape(await rules_text(self.repo, tenant_id))}\n\n"
            f"{t(lang, 'ru_hint', max=RULES_MAX_LENGTH)}"
        )
        rows = [
            [button(t(lang, "btn_edit_rules"), p + "ed:rules")],
            [button(t(lang, "btn_reset_rules"), p + "rureset")],
            [button(t(lang, "btn_back"), p + "set")],
        ]
        return text, InlineKeyboardMarkup(rows)

    async def _stopwords_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        words = await self.repo.stopwords(tenant_id)
        body = "\n".join(escape(w) for w in words) if words else t(lang, "sw_empty")
        rows = [
            [button(t(lang, "btn_sw_add"), p + "ed:sw_add"), button(t(lang, "btn_sw_del"), p + "ed:sw_del")],
            [button(t(lang, "btn_back"), p + "set")],
        ]
        return f"<b>{t(lang, 'sw_title', n=len(words))}</b>\n\n{body}", InlineKeyboardMarkup(rows)

    async def _links_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        links = await self.repo.json_setting(tenant_id, "allowed_links")
        body = "\n".join(escape(link) for link in links) if links else t(lang, "ln_empty")
        rows = [[button(t(lang, "btn_ln_add"), p + "ed:ln_add")]]
        if links:
            rows.append([button(t(lang, "btn_ln_clear"), p + "lnclr")])
        rows.append([button(t(lang, "btn_back"), p + "set")])
        return f"<b>{t(lang, 'ln_title')}</b>\n\n{t(lang, 'ln_hint')}\n\n{body}", InlineKeyboardMarkup(rows)
