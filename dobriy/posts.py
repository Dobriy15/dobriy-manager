import asyncio
import contextlib
import logging
import re
import time
from datetime import datetime, timedelta

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from dobriy.config import DELETE_AFTER_CHOICES, POST_CHECK_SECONDS, REPEAT_CHOICES, TIMEZONE, local_now
from dobriy.i18n import t
from dobriy.repo import Repo
from dobriy.tenants import Tenants
from dobriy.ui import Screen, button, parse_button

logger = logging.getLogger("dobriy")

POST_FIELDS = ("post_new", "announce", "post_button", "post_date")
TARGETS = ("channel", "group", "both")
PRESETS = {"1h": 3600, "3h": 3 * 3600}
TOMORROW_HOURS = (10, 19)
REPEAT_SECONDS = {"1d": 86400, "7d": 7 * 86400}
MAX_AHEAD_DAYS = 60
DATE = re.compile(r"^(?:(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\s+)?(\d{1,2})[:.](\d{2})$")


def when(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, TIMEZONE).strftime("%d.%m %H:%M")


def parse_when(text: str, now: datetime | None = None) -> float | None:
    now = now or local_now()
    match = DATE.match(text.strip())
    if not match:
        return None
    day, month, year, hour, minute = match.groups()
    try:
        if day:
            year_value = int(year) + (2000 if year and len(year) == 2 else 0) if year else now.year
            moment = now.replace(
                year=year_value, month=int(month), day=int(day), hour=int(hour), minute=int(minute), second=0
            )
            if not year and moment < now:
                moment = moment.replace(year=now.year + 1)
        else:
            moment = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
            if moment <= now:
                moment += timedelta(days=1)
    except ValueError:
        return None
    if moment <= now or moment > now + timedelta(days=MAX_AHEAD_DAYS):
        return None
    return moment.timestamp()


def friendly_error(lang: str, error: str) -> str:
    lowered = error.lower()
    if "rights" in lowered or "admin" in lowered or "forbidden" in lowered:
        return t(lang, "po_need_rights")
    if "message to copy not found" in lowered:
        return t(lang, "po_source_gone")
    return error


class Posts:
    ACTIONS = (
        "ponew",
        "anset",
        "anpub",
        "ansch",
        "ptg",
        "ppin",
        "pbtn",
        "pbdel",
        "pprev",
        "pnow",
        "pat",
        "pdate",
        "pcan",
        "pdel",
        "prep",
        "pdla",
    )
    SCREENS = ("po", "pe", "pt", "pl", "an")
    FIELDS = POST_FIELDS

    LEVEL = 2

    def __init__(self, repo: Repo, tenants: Tenants, cleaner=None):
        self.repo = repo
        self.tenants = tenants
        self.cleaner = cleaner

    def _markup(self, post) -> InlineKeyboardMarkup | None:
        if post.button_text and post.button_url:
            return InlineKeyboardMarkup([[InlineKeyboardButton(post.button_text, url=post.button_url)]])
        return None

    async def _default_targets(self, tenant_id: int) -> str:
        chats = await self.repo.chats_of(tenant_id)
        if "channel" in chats and "group" in chats:
            return "both"
        return "channel" if "channel" in chats else "group"

    async def _target_names(self, post, lang: str) -> str:
        return t(lang, f"po_t_{post.targets}")

    async def publish(self, bot: Bot, post_id: int) -> list[str]:
        return (await self._publish(bot, post_id))[1]

    async def _publish(self, bot: Bot, post_id: int) -> tuple[int, list[str]]:
        post = await self.repo.post(post_id)
        chats = await self.repo.chats_of(post.tenant_id)
        lang = await self.tenants.lang_of(post.created_by)
        kinds = ("channel", "group") if post.targets == "both" else (post.targets,)
        errors, sent = [], 0
        for kind in kinds:
            ref = chats.get(kind)
            if ref is None:
                errors.append(f"{t(lang, 'po_t_' + kind)}: {t(lang, 'not_connected')}")
                continue
            try:
                copied = await bot.copy_message(
                    ref.chat_id, post.source_chat_id, post.source_message_id, reply_markup=self._markup(post)
                )
                sent += 1
                if post.delete_after and self.cleaner is not None:
                    await self.cleaner(bot, ref.chat_id, copied.message_id, time.time() + post.delete_after)
                if post.pin and kind == "group":
                    with contextlib.suppress(TelegramError):
                        await bot.pin_chat_message(ref.chat_id, copied.message_id, disable_notification=True)
            except TelegramError as e:
                errors.append(f"{t(lang, 'po_t_' + kind)}: {friendly_error(lang, str(e))}")
                logger.warning(f"Post {post_id} not published to {kind} of tenant {post.tenant_id}: {e}")
        values = {"status": "sent" if sent else "failed", "sent_at": time.time(), "error": "; ".join(errors) or None}
        if post.repeat in REPEAT_SECONDS:
            step = REPEAT_SECONDS[post.repeat]
            following = max(post.send_at or 0, time.time() - step) + step
            while following <= time.time():
                following += step
            values.update(status="scheduled", send_at=following)
        await self.repo.update_post(post_id, **values)
        if sent:
            await self.repo.incr(post.tenant_id, "post_sent")
            logger.info(f"POST | tenant={post.tenant_id} | post={post_id} | targets={post.targets}")
        return sent, errors

    async def publish_due(self, bot: Bot) -> int:
        count = 0
        for post in await self.repo.due_posts(time.time()):
            await self.repo.update_post(post.id, status="sending")
            lang = await self.tenants.lang_of(post.created_by)
            if not (await self.repo.access(post.tenant_id)).active:
                await self.repo.update_post(post.id, status="failed", error=t(lang, "po_access"))
                errors = [t(lang, "po_access")]
                sent = 0
            else:
                sent, errors = await self._publish(bot, post.id)
            if post.repeat and not errors:
                count += 1
                continue
            key = "po_notify_sent" if sent else "po_notify_failed"
            with contextlib.suppress(TelegramError):
                await bot.send_message(
                    post.created_by,
                    t(lang, key, id=post.id, targets=t(lang, f"po_t_{post.targets}"), error="; ".join(errors)),
                )
            count += 1
        return count

    async def loop(self, bot: Bot) -> None:
        while True:
            try:
                await self.publish_due(bot)
            except Exception:
                logger.exception("Scheduled posts failed")
            await asyncio.sleep(POST_CHECK_SECONDS)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        pending = context.user_data.get("await")
        if not pending or pending.get("field") not in POST_FIELDS:
            return False
        user_id = update.effective_user.id
        tenant_id, field = pending["tenant"], pending["field"]
        if not await self.tenants.can_manage(user_id, tenant_id):
            context.user_data.pop("await", None)
            return True
        lang = await self.tenants.lang_of(user_id)
        message = update.message
        text = (message.text or "").strip()
        if field in ("post_new", "announce"):
            if message.successful_payment or message.text and message.text.startswith("/"):
                return True
            post_id = await self.repo.add_post(
                tenant_id=tenant_id,
                kind="announce" if field == "announce" else "post",
                status="template" if field == "announce" else "draft",
                source_chat_id=message.chat_id,
                source_message_id=message.message_id,
                targets=await self._default_targets(tenant_id),
                pin=1 if field == "announce" else 0,
                created_by=user_id,
            )
            if field == "announce":
                old = await self.repo.setting(tenant_id, "announce_post")
                if old.isdigit():
                    previous = await self.repo.post(int(old))
                    if previous and previous.button_url:
                        await self.repo.update_post(
                            post_id, button_text=previous.button_text, button_url=previous.button_url
                        )
                    await self.repo.delete_post(int(old))
                await self.repo.set_setting(tenant_id, "announce_post", str(post_id))
                screen, notice = "an", t(lang, "an_saved")
            else:
                screen, notice = f"pe:{post_id}", t(lang, "saved")
        elif field == "post_button":
            parsed = parse_button(text)
            if parsed is None:
                await message.reply_text(t(lang, "bad_button"))
                return True
            await self.repo.update_post(pending["post"], button_text=parsed["text"], button_url=parsed["url"])
            post = await self.repo.post(pending["post"])
            screen, notice = ("an" if post.status == "template" else f"pe:{post.id}"), t(lang, "saved")
        else:
            moment = parse_when(text)
            if moment is None:
                await message.reply_text(t(lang, "po_bad_date"))
                return True
            await self.repo.update_post(pending["post"], status="scheduled", send_at=moment)
            screen, notice = f"pe:{pending['post']}", t(lang, "po_scheduled_done", date=when(moment))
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
        post = await self.repo.post(int(arg.split(":")[0])) if arg.split(":")[0].isdigit() else None
        if post is not None and post.tenant_id != tenant_id:
            return "", "po"
        if name in ("ponew", "anset"):
            field = "post_new" if name == "ponew" else "announce"
            context.user_data["await"] = {"tenant": tenant_id, "field": field}
            return "", f"ask:{field}"
        if post is None:
            if name == "anpub" or name == "ansch":
                return await self._announce(context.bot, user_id, tenant_id, lang, now=name == "anpub")
            return "", "po"
        if name == "ptg":
            target = arg.split(":")[1] if ":" in arg else ""
            if target in TARGETS:
                await self.repo.update_post(post.id, targets=target)
        elif name == "ppin":
            await self.repo.update_post(post.id, pin=0 if post.pin else 1)
        elif name == "pbtn":
            context.user_data["await"] = {"tenant": tenant_id, "field": "post_button", "post": post.id}
            return "", "ask:post_button"
        elif name == "pbdel":
            await self.repo.update_post(post.id, button_text=None, button_url=None)
        elif name == "pprev":
            with contextlib.suppress(TelegramError):
                await context.bot.copy_message(
                    user_id, post.source_chat_id, post.source_message_id, reply_markup=self._markup(post)
                )
            return t(lang, "po_preview_sent"), self._back(post)
        elif name == "pnow":
            if not (await self.repo.access(tenant_id)).active:
                return t(lang, "po_access"), self._back(post)
            errors = await self.publish(context.bot, post.id)
            fresh = await self.repo.post(post.id)
            if fresh.status == "sent" or fresh.status == "scheduled" and not errors:
                return t(lang, "po_published") + (f" ({'; '.join(errors)})" if errors else ""), "po"
            return t(lang, "po_publish_failed", error="; ".join(errors)), f"pe:{post.id}"
        elif name == "pat":
            preset = arg.split(":")[1] if ":" in arg else ""
            moment = self._preset(preset)
            if moment:
                await self.repo.update_post(post.id, status="scheduled", send_at=moment)
                return t(lang, "po_scheduled_done", date=when(moment)), f"pe:{post.id}"
        elif name == "pdate":
            context.user_data["await"] = {"tenant": tenant_id, "field": "post_date", "post": post.id}
            return "", "ask:post_date"
        elif name == "pcan":
            await self.repo.update_post(post.id, status="draft", send_at=None)
        elif name == "prep":
            following = REPEAT_CHOICES[(REPEAT_CHOICES.index(post.repeat) + 1) % len(REPEAT_CHOICES)]
            await self.repo.update_post(post.id, repeat=following)
        elif name == "pdla":
            current = DELETE_AFTER_CHOICES.index(post.delete_after) if post.delete_after in DELETE_AFTER_CHOICES else 0
            following = DELETE_AFTER_CHOICES[(current + 1) % len(DELETE_AFTER_CHOICES)]
            await self.repo.update_post(post.id, delete_after=following)
        elif name == "pdel":
            await self.repo.delete_post(post.id)
            return t(lang, "po_deleted"), "po"
        return "", self._back(post)

    @staticmethod
    def _back(post) -> str:
        return "an" if post.status == "template" else f"pe:{post.id}"

    @staticmethod
    def _preset(preset: str) -> float | None:
        if preset in PRESETS:
            return time.time() + PRESETS[preset]
        if preset.startswith("tm") and preset[2:].isdigit():
            moment = (local_now() + timedelta(days=1)).replace(hour=int(preset[2:]), minute=0, second=0, microsecond=0)
            return moment.timestamp()
        return None

    async def _announce(self, bot: Bot, user_id: int, tenant_id: int, lang: str, now: bool) -> tuple[str, str]:
        template_id = await self.repo.setting(tenant_id, "announce_post")
        template = await self.repo.post(int(template_id)) if template_id.isdigit() else None
        if template is None:
            return "", "an"
        post_id = await self.repo.add_post(
            tenant_id=tenant_id,
            kind="announce",
            status="draft",
            source_chat_id=template.source_chat_id,
            source_message_id=template.source_message_id,
            button_text=template.button_text,
            button_url=template.button_url,
            targets=await self._default_targets(tenant_id),
            pin=1,
            created_by=user_id,
        )
        if not now:
            return "", f"pt:{post_id}"
        if not (await self.repo.access(tenant_id)).active:
            return t(lang, "po_access"), "an"
        errors = await self.publish(bot, post_id)
        if (await self.repo.post(post_id)).status == "sent":
            return t(lang, "po_published") + (f" ({'; '.join(errors)})" if errors else ""), "an"
        return t(lang, "po_publish_failed", error="; ".join(errors)), "an"

    async def render(self, bot: Bot, tenant_id: int, lang: str, screen: str) -> Screen:
        kind, _, arg = screen.partition(":")
        p = f"t{tenant_id}:"
        if kind == "pe" and arg.isdigit():
            return await self._editor(tenant_id, lang, int(arg))
        if kind == "pt" and arg.isdigit():
            return self._time_screen(tenant_id, lang, int(arg))
        if kind == "pl":
            return await self._list(tenant_id, lang)
        if kind == "an":
            return await self._announce_screen(tenant_id, lang)
        scheduled = await self.repo.posts_of(tenant_id, ("scheduled",))
        sent = await self.repo.period(tenant_id, 30)
        lines = [t(lang, "po_title"), "", t(lang, "po_intro"), ""]
        lines.append(t(lang, "po_scheduled_count", n=len(scheduled)))
        if scheduled:
            lines.append(t(lang, "po_next", date=when(scheduled[0].send_at)))
        lines.append(t(lang, "po_sent_30", n=sent["post_sent"]))
        rows = [
            [button(t(lang, "btn_po_new"), p + "ponew")],
            [button(t(lang, "btn_po_announce"), p + "an")],
            [button(t(lang, "btn_po_list", n=len(scheduled)), p + "pl")],
            [button(t(lang, "btn_rss"), p + "rs"), button(t(lang, "btn_suggest"), p + "sg")],
            [button(t(lang, "btn_back"), p + "m")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    def _status(self, post, lang: str) -> str:
        if post.status == "scheduled" and post.repeat:
            return t(lang, "po_status_repeat", date=when(post.send_at), every=t(lang, f"po_repeat_{post.repeat}"))
        if post.status == "scheduled":
            return t(lang, "po_status_scheduled", date=when(post.send_at))
        if post.status == "sent":
            return t(lang, "po_status_sent", date=when(post.sent_at))
        if post.status == "failed":
            return t(lang, "po_status_failed", error=post.error or "")
        return t(lang, "po_status_draft")

    async def _editor(self, tenant_id: int, lang: str, post_id: int) -> Screen:
        p = f"t{tenant_id}:"
        post = await self.repo.post(post_id)
        if post is None or post.tenant_id != tenant_id:
            return t(lang, "po_deleted"), InlineKeyboardMarkup([[button(t(lang, "btn_back"), p + "po")]])
        chats = await self.repo.chats_of(tenant_id)
        lines = [
            t(lang, "po_editor_title", id=post.id),
            "",
            t(lang, "po_where", targets=t(lang, f"po_t_{post.targets}")),
            t(lang, "po_pin", state=t(lang, "on" if post.pin else "off")),
            t(lang, "po_button", button=post.button_text or t(lang, "po_no_button")),
            t(lang, "po_repeat", every=self._repeat_label(lang, post.repeat)),
            t(lang, "po_autodelete", after=self._delete_label(lang, post.delete_after)),
            t(lang, "po_state", status=self._status(post, lang)),
        ]
        both = "channel" in chats and "group" in chats
        targets = [code for code in TARGETS if code == "both" and both or code in chats]
        rows = [
            [
                button(
                    (f"[{t(lang, 'po_t_' + code)}]" if code == post.targets else t(lang, "po_t_" + code)),
                    f"{p}ptg:{post.id}:{code}",
                )
                for code in targets
            ]
        ]
        if "group" in chats:
            rows.append(
                [button(t(lang, "btn_po_pin", state=t(lang, "on" if post.pin else "off")), f"{p}ppin:{post.id}")]
            )
        if post.button_url:
            rows.append([button(t(lang, "btn_po_button_del"), f"{p}pbdel:{post.id}")])
        else:
            rows.append([button(t(lang, "btn_po_button_add"), f"{p}pbtn:{post.id}")])
        if post.status != "template":
            rows.append(
                [
                    button(t(lang, "btn_po_repeat", every=self._repeat_label(lang, post.repeat)), f"{p}prep:{post.id}"),
                    button(
                        t(lang, "btn_po_autodelete", after=self._delete_label(lang, post.delete_after)),
                        f"{p}pdla:{post.id}",
                    ),
                ]
            )
        rows.append([button(t(lang, "btn_po_preview"), f"{p}pprev:{post.id}")])
        if post.status in ("draft", "failed", "scheduled"):
            rows.append([button(t(lang, "btn_po_now"), f"{p}pnow:{post.id}")])
        if post.status == "scheduled":
            rows.append([button(t(lang, "btn_po_unschedule"), f"{p}pcan:{post.id}")])
        elif post.status in ("draft", "failed"):
            rows.append([button(t(lang, "btn_po_schedule"), f"{p}pt:{post.id}")])
        rows.append([button(t(lang, "btn_po_delete"), f"{p}pdel:{post.id}"), button(t(lang, "btn_back"), p + "po")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    @staticmethod
    def _repeat_label(lang: str, repeat: str) -> str:
        return t(lang, f"po_repeat_{repeat}") if repeat else t(lang, "off")

    @staticmethod
    def _delete_label(lang: str, seconds: int) -> str:
        if not seconds:
            return t(lang, "off")
        if seconds < 86400:
            return t(lang, "fn_d_hours", n=seconds // 3600)
        return t(lang, "fn_d_days", n=seconds // 86400)

    def _time_screen(self, tenant_id: int, lang: str, post_id: int) -> Screen:
        p = f"t{tenant_id}:"
        tz = str(TIMEZONE)
        rows = [
            [
                button(t(lang, "btn_pt_1h"), f"{p}pat:{post_id}:1h"),
                button(t(lang, "btn_pt_3h"), f"{p}pat:{post_id}:3h"),
            ],
            [
                button(t(lang, "btn_pt_tomorrow", time=f"{hour:02d}:00"), f"{p}pat:{post_id}:tm{hour}")
                for hour in TOMORROW_HOURS
            ],
            [button(t(lang, "btn_pt_custom"), f"{p}pdate:{post_id}")],
            [button(t(lang, "btn_back"), f"{p}pe:{post_id}")],
        ]
        return t(lang, "po_time_title", id=post_id, tz=tz), InlineKeyboardMarkup(rows)

    async def _list(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        scheduled = await self.repo.posts_of(tenant_id, ("scheduled",))
        lines = [t(lang, "po_list_title"), ""]
        rows = []
        for post in scheduled:
            label = t(
                lang, "po_list_line", id=post.id, date=when(post.send_at), targets=t(lang, f"po_t_{post.targets}")
            )
            if post.repeat:
                label += f" · {t(lang, 'po_repeat_' + post.repeat)}"
            lines.append(label)
            rows.append([button(label[:60], f"{p}pe:{post.id}")])
        if not scheduled:
            lines.append(t(lang, "po_none"))
        rows.append([button(t(lang, "btn_back"), p + "po")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)

    async def _announce_screen(self, tenant_id: int, lang: str) -> Screen:
        p = f"t{tenant_id}:"
        template_id = await self.repo.setting(tenant_id, "announce_post")
        template = await self.repo.post(int(template_id)) if template_id.isdigit() else None
        lines = [t(lang, "an_title"), ""]
        if template is None:
            lines.append(t(lang, "an_empty"))
            rows = [[button(t(lang, "btn_an_set"), p + "anset")]]
        else:
            lines.append(t(lang, "an_ready", button=template.button_text or t(lang, "po_no_button")))
            rows = [
                [button(t(lang, "btn_an_publish"), p + "anpub")],
                [button(t(lang, "btn_an_schedule"), p + "ansch")],
                [button(t(lang, "btn_po_preview"), f"{p}pprev:{template.id}")],
                [
                    button(
                        t(lang, "btn_po_button_del" if template.button_url else "btn_an_button"),
                        f"{p}{'pbdel' if template.button_url else 'pbtn'}:{template.id}",
                    )
                ],
                [button(t(lang, "btn_an_change"), p + "anset")],
            ]
        rows.append([button(t(lang, "btn_back"), p + "po")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)
